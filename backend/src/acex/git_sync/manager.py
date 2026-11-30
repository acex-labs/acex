"""Git repositories that ConfigMaps are read from, and keeping each API process's ConfigMaps in step with them.

Each API process holds its ConfigMaps in memory, so each one checks the repositories itself: at startup,
every `poll_interval_seconds` after that, and at once in the process that answers a change or a sync
request. Asking costs one `git ls-remote`; only a branch that moved, or a repository whose settings
changed, is fetched and loaded again.

A new commit replaces the repository's ConfigMaps only when every file in it imports. If one fails, the
ConfigMaps already loaded stay in use and `last_error` says which file failed, so a broken push never
leaves devices compiled from half of the ConfigMaps.
"""

import ast
import asyncio
import contextlib
import fcntl
import logging
import re
import secrets
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import httpx
from acex.compilers.config_compiler import ConfigCompiler, ConfigMapLoadError
from acex.git_sync.git import Git, GitAuth, GitError, HttpsTokenAuth
from acex.git_sync.gitlab import GitHostError, GitLab, WaitingMergeRequests
from acex.models.git_repository import GitRepositoryRow
from acex.settings import GitSyncSettings
from acex_devkit.models.git_repository import (
    GIT_AUTH_CREDENTIAL_TYPES,
    GitAuthMethod,
    GitRepositoryCreate,
    GitRepositoryResponse,
    GitRepositoryTree,
    GitRepositoryUpdate,
    MergeRequestCreate,
    MergeRequestListError,
    MergeRequestResponse,
    OpenMergeRequest,
    OpenMergeRequests,
)
from cryptography import x509
from fastapi import HTTPException
from sqlmodel import select

logger = logging.getLogger("acex.git_sync")

#: The fields that decide what is checked out and loaded; changing one loads the repository again.
_SOURCE_FIELDS = ("url", "branch", "path", "auth_method", "credential_id", "username", "site")

#: How a merge request that ACEX sends names its sender, in the last line of its text.
_SENT_FROM_ACEX_BY = "Sent from ACEX by "
#: How long what a git host said about its open merge requests is used before it is asked again, in seconds. Every
#: open page of the web interface asks for them.
_WAITING_SECONDS = 60.0
#: The same for an answer in which the host had not yet worked out whether each can be merged: it has soon.
_UNCHECKED_SECONDS = 5.0
#: How long a git host gets to say which merge requests are open, in seconds: a page waits for the answer.
_WAITING_TIMEOUT = 10.0
#: How many repositories are asked about at the same time, so that a page waits about as long for a host that does
#: not answer whether it has one repository or many.
_WAITING_AT_ONCE = 8

#: What a git host said about the open merge requests of a repository, or why it could not be asked.
_Waiting = WaitingMergeRequests | str


def _usable_for(answer: _Waiting) -> float:
    """How long an answer is used before the host is asked again, in seconds."""
    return _UNCHECKED_SECONDS if isinstance(answer, WaitingMergeRequests) and not answer.checked else _WAITING_SECONDS


class GitRepositoryNotFound(LookupError):
    pass


class GitRepositoryConflict(ValueError):
    pass


def _python(content: str) -> None:
    try:
        ast.parse(content)
    except SyntaxError as exc:
        raise ValueError(f"The file is not Python that can be read: line {exc.lineno}: {exc.msg}") from exc


def _sender(description: str) -> str | None:
    """The ACEX user that a merge request names as its sender, or None for one that was not sent from ACEX."""
    lines = description.strip().splitlines()
    last = lines[-1].strip() if lines else ""
    if last.startswith(_SENT_FROM_ACEX_BY) and last.endswith("."):
        return last[len(_SENT_FROM_ACEX_BY) : -1] or None
    return None


def _new_branch(path: str) -> str:
    """A branch for one merge request, named after the file, that no earlier one has."""
    stem = re.sub(r"[^a-z0-9]+", "-", PurePosixPath(path).stem.lower()).strip("-")[:40]
    return f"acex/{stem or 'config-map'}-{secrets.token_hex(3)}"


class GitSyncManager:
    def __init__(
        self,
        db_manager,
        compiler: ConfigCompiler,
        credential_manager,
        settings: GitSyncSettings,
        git: Git | None = None,
        http_transport: httpx.BaseTransport | None = None,
    ):
        """`http_transport` carries the calls to a git host's API; the tests give one that answers by itself."""
        self.db = db_manager
        self.compiler = compiler
        self.credentials = credential_manager
        self.settings = settings
        self.checkout_root = Path(settings.checkout_dir or Path(tempfile.gettempdir()) / "acex-git-sync")
        self._git = git
        self._http_transport = http_transport
        # One sync at a time in this process: the poll and a request must not check out the same directory.
        self._lock = threading.RLock()
        # Repository id -> (its source fields, the commit fetched for them) in this process. A commit whose
        # ConfigMaps failed to load is kept too, so it is not fetched again at every poll.
        self._fetched: dict[int, tuple[tuple, str]] = {}
        # Repository id -> (when its git host was asked for its open merge requests, what it was asked about, and
        # the answer) in this process.
        self._waiting: dict[int, tuple[float, tuple, _Waiting]] = {}
        # How many times an answer has been forgotten: one that was asked for before that is not remembered.
        self._waiting_forgotten = 0
        # Repository id -> why its git host could not be asked, as it was logged, so that it is logged once.
        self._waiting_failed: dict[int, str] = {}
        self._waiting_lock = threading.Lock()
        # Held while the git hosts are asked: pages that ask at the same moment make one question to each host.
        self._asking_lock = threading.Lock()
        self._clock = time.monotonic

    @property
    def git(self) -> Git:
        # Made when first needed, so a backend without git still starts and serves everything else.
        if self._git is None:
            self._git = Git(timeout=self.settings.timeout_seconds)
        return self._git

    # ── Repositories ─────────────────────────────────────────────

    def repositories(self) -> list[GitRepositoryResponse]:
        with self._session() as session:
            rows = session.exec(select(GitRepositoryRow).order_by(GitRepositoryRow.name)).all()
            return [self.response(row) for row in rows]

    def repository(self, repo_id: int) -> GitRepositoryResponse:
        with self._session() as session:
            return self.response(self._row(session, repo_id))

    def create(self, payload: GitRepositoryCreate, *, created_by: str) -> GitRepositoryResponse:
        """Save the repository and, when it is enabled, sync it at once so the answer says how that went."""
        self._check_credential(payload.auth_method, payload.credential_id)
        self._check_token_credential(payload.webhook_credential_id, "webhook secret")
        self._check_token_credential(payload.merge_request_credential_id, "merge request token")
        self._check_ca_certificate(payload.ca_certificate)
        with self._session() as session:
            self._check_name_free(session, payload.name)
            row = GitRepositoryRow(**payload.model_dump(mode="json"), created_by=created_by, updated_by=created_by)
            session.add(row)
            session.commit()
            session.refresh(row)
            repo_id = row.id
        if payload.enabled:
            self.sync(repo_id)
        return self.repository(repo_id)

    def update(self, repo_id: int, payload: GitRepositoryUpdate, *, updated_by: str) -> GitRepositoryResponse:
        """Change the fields sent. A change to what is checked out loads the repository again at once."""
        changes = payload.model_dump(mode="json", include=payload.model_fields_set)
        with self._session() as session:
            row = self._row(session, repo_id)
            for field, value in changes.items():
                # Only these can be cleared; the rest keep their value when sent as null.
                if value is not None or field in (
                    "credential_id",
                    "username",
                    "ca_certificate",
                    "site",
                    "webhook_credential_id",
                    "merge_request_credential_id",
                ):
                    setattr(row, field, value)
            if "name" in changes:
                self._check_name_free(session, row.name, but=repo_id)
            if GIT_AUTH_CREDENTIAL_TYPES[GitAuthMethod(row.auth_method)] is None:
                row.credential_id = None
            self._check_credential(GitAuthMethod(row.auth_method), row.credential_id)
            self._check_token_credential(row.webhook_credential_id, "webhook secret")
            self._check_token_credential(row.merge_request_credential_id, "merge request token")
            self._check_ca_certificate(row.ca_certificate)
            row.updated_by = updated_by
            row.updated_at = datetime.now(UTC)
            session.add(row)
            session.commit()
        self.sync(repo_id)
        return self.repository(repo_id)

    def webhook(self, repo_id: int) -> tuple[str, str] | None:
        """The branch the repository follows and the secret its webhook carries, or None when it has no webhook: no such
        repository, a disabled one, no webhook credential, or a credential that is gone or has no token."""
        with self._session() as session:
            row = session.get(GitRepositoryRow, repo_id)
            if row is None or not row.enabled or row.webhook_credential_id is None:
                return None
            branch, credential_id = row.branch, row.webhook_credential_id
        try:
            secret = self.credentials.get_secret(credential_id).fields.get("token")
        except HTTPException:
            logger.warning(f"Git repository {repo_id}: the webhook credential {credential_id} could not be read")
            return None
        return (branch, secret) if secret else None

    def delete(self, repo_id: int) -> None:
        """Delete the repository: its ConfigMaps are no longer used and its checkout is removed."""
        with self._session() as session:
            session.delete(self._row(session, repo_id))
            session.commit()
        with self._lock:
            self._forget(repo_id)
            with self._checkout_lock(repo_id):
                shutil.rmtree(self._checkout_dir(repo_id), ignore_errors=True)
                (self.checkout_root / f"{repo_id}.ca.pem").unlink(missing_ok=True)

    def tree(self, repo_id: int) -> GitRepositoryTree:
        """The directories and files on the branch the repository follows, as its git host lists them now."""
        _, branch, host = self._git_host(repo_id)
        with host:
            directories, files, truncated = host.tree(branch)
        return GitRepositoryTree(branch=branch, directories=directories, files=files, truncated=truncated)

    def merge_request(
        self, repo_id: int, payload: MergeRequestCreate, *, sent_by: str, author: tuple[str, str] | None = None
    ) -> MergeRequestResponse:
        """Commit the file to a new branch of the repository and open a merge request into the branch it follows.

        `sent_by` is named in the merge request, which the token's own user opens; `author` is the name and email
        address the commit is written in.
        """
        _python(payload.content)
        name, branch, host = self._git_host(repo_id)
        with host:
            exists = host.file_exists(payload.path, branch)
            if exists and not payload.replace:
                raise GitRepositoryConflict(f"{payload.path} is already on {branch}: send replace to change it")
            source = _new_branch(payload.path)
            host.commit_file(
                branch=source,
                start_branch=branch,
                path=payload.path,
                content=payload.content,
                message=payload.title,
                replace=exists,
                author=author,
            )
            description = "\n\n".join(
                filter(None, [(payload.description or "").strip(), f"{_SENT_FROM_ACEX_BY}{sent_by}."])
            )
            try:
                opened = host.open_merge_request(
                    source=source, target=branch, title=payload.title, description=description
                )
            except GitHostError:
                # No merge request asks for the branch, so nobody would find it.
                host.delete_branch(source)
                raise
        logger.info(f"Git repository {name}: merge request {opened.number} sent by {sent_by} for {payload.path}")
        self.forget_merge_requests(repo_id)
        return MergeRequestResponse(
            url=opened.url, number=opened.number, source_branch=source, target_branch=branch, path=payload.path
        )

    def open_merge_requests(self) -> OpenMergeRequests:
        """The merge requests that wait to be merged into the branch each repository follows, the newest first.

        The enabled repositories that have a merge request token are asked, each at its own git host and at most once
        in `_WAITING_SECONDS` in this process. One that ACEX sends, and what the repository's webhook reports (a merge
        request that was opened, changed, merged or closed, or a push to the followed branch, which a merge is), make
        the host be asked again at once. A repository whose host could not be asked is named in `errors` and leaves
        the others as they are.
        """
        with self._session() as session:
            rows = session.exec(
                select(GitRepositoryRow)
                .where(GitRepositoryRow.enabled, GitRepositoryRow.merge_request_credential_id.is_not(None))
                .order_by(GitRepositoryRow.name)
            ).all()
            repositories = [
                (row.id, row.name, row.site, row.branch, (row.url, row.branch, row.merge_request_credential_id))
                for row in rows
            ]
        with self._asking_lock:
            answers = self._waiting_in(repositories)
        found = OpenMergeRequests()
        for repo_id, name, site, branch, _ in repositories:
            answer = answers[repo_id]
            if isinstance(answer, str):
                found.errors.append(MergeRequestListError(repository_id=repo_id, repository=name, error=answer))
                continue
            found.truncated = found.truncated or answer.more
            found.items += [
                OpenMergeRequest(
                    repository_id=repo_id,
                    repository=name,
                    site=site,
                    number=one.number,
                    url=one.url,
                    title=one.title,
                    source_branch=one.source_branch,
                    target_branch=branch,
                    author=one.author,
                    sent_by=_sender(one.description),
                    has_conflicts=one.has_conflicts,
                    created_at=one.created_at,
                )
                for one in answer.listed
            ]
        found.items.sort(key=lambda item: item.created_at, reverse=True)
        return found

    def _waiting_in(self, repositories: list[tuple]) -> dict[int, _Waiting]:
        """What the git host of each repository says is open, by repository id: what is remembered where that is
        new enough, and otherwise what the host says now."""
        now = self._clock()
        answers: dict[int, _Waiting] = {}
        due: list[tuple[int, tuple]] = []
        with self._waiting_lock:
            known = {repo_id for repo_id, *_ in repositories}
            for memory in (self._waiting, self._waiting_failed):
                for repo_id in set(memory) - known:
                    del memory[repo_id]
            forgotten = self._waiting_forgotten
            for repo_id, *_, asked_about in repositories:
                remembered = self._waiting.get(repo_id)
                if (
                    remembered is None
                    or remembered[1] != asked_about
                    or now - remembered[0] >= _usable_for(remembered[2])
                ):
                    due.append((repo_id, asked_about))
                else:
                    answers[repo_id] = remembered[2]
        if not due:
            return answers
        # The database and the credentials are read here, and only the hosts are asked side by side.
        hosts = [self._waiting_host(repo_id) for repo_id, _ in due]
        with ThreadPoolExecutor(max_workers=min(len(due), _WAITING_AT_ONCE)) as pool:
            said = list(pool.map(self._ask_for_waiting, hosts))
        with self._waiting_lock:
            for (repo_id, asked_about), answer in zip(due, said, strict=True):
                answers[repo_id] = answer
                # Forgotten while the host was asked: the answer can be from before what changed.
                if self._waiting_forgotten == forgotten:
                    self._waiting[repo_id] = (now, asked_about, answer)
                failed = answer if isinstance(answer, str) else None
                if failed and self._waiting_failed.get(repo_id) != failed:
                    logger.warning(f"Git repository {repo_id}: its open merge requests could not be listed: {failed}")
                if failed:
                    self._waiting_failed[repo_id] = failed
                else:
                    self._waiting_failed.pop(repo_id, None)
        return answers

    def _waiting_host(self, repo_id: int) -> tuple[str, GitLab] | str:
        """The branch the repository follows and its git host, or why the host cannot be asked."""
        try:
            _, branch, host = self._git_host(repo_id, timeout=_WAITING_TIMEOUT)
        except (GitRepositoryConflict, GitRepositoryNotFound) as exc:
            return str(exc)
        return branch, host

    @staticmethod
    def _ask_for_waiting(asked: tuple[str, GitLab] | str) -> _Waiting:
        """What a git host says is open into the followed branch, or why it could not be asked."""
        if isinstance(asked, str):
            return asked
        branch, host = asked
        try:
            with host:
                return host.open_merge_requests(branch)
        except GitHostError as exc:
            return str(exc)

    def forget_merge_requests(self, repo_id: int) -> None:
        """Forget what the repository's git host said about its open merge requests, so that it is asked again:
        something has changed them."""
        with self._waiting_lock:
            self._waiting.pop(repo_id, None)
            self._waiting_forgotten += 1

    def _git_host(self, repo_id: int, timeout: float = 30) -> tuple[str, str, GitLab]:
        """The repository's name, the branch it follows and its git host, signed in with the merge request token."""
        with self._session() as session:
            row = self._row(session, repo_id)
            name, url, branch, credential_id = row.name, row.url, row.branch, row.merge_request_credential_id
            ca_file = self._ca_file(row)
        if credential_id is None:
            raise GitRepositoryConflict(f"Git repository {name} has no merge request token")
        try:
            token = self.credentials.get_secret(credential_id).fields.get("token")
        except HTTPException as exc:
            raise GitRepositoryConflict(f"Credential {credential_id}: {exc.detail}") from exc
        if not token:
            raise GitRepositoryConflict(f"Credential {credential_id} has no token")
        return name, branch, GitLab(url, token, ca_file=ca_file, timeout=timeout, transport=self._http_transport)

    # ── Syncing ──────────────────────────────────────────────────

    def sync(self, repo_id: int, force: bool = False) -> GitRepositoryResponse:
        """Load the repository's ConfigMaps again if its branch has moved or its settings changed.

        `force` fetches and loads even when nothing has, for example to retry a commit that failed.
        """
        # A push to the followed branch is what a merge is, and a change to the repository can move what is asked for.
        self.forget_merge_requests(repo_id)
        with self._lock:
            with self._session() as session:
                row = self._row(session, repo_id)
                if row.enabled:
                    self._sync_row(session, row, force)
                else:
                    self._forget(repo_id)
        return self.repository(repo_id)

    def sync_all(self) -> None:
        """Bring every enabled repository up to date, and drop the ConfigMaps of any no longer enabled."""
        with self._lock, self._session() as session:
            rows = session.exec(select(GitRepositoryRow)).all()
            enabled = {row.id for row in rows if row.enabled}
            for repo_id in {*self._fetched, *self._loaded_ids()} - enabled:
                self._forget(repo_id)
            for row in rows:
                if row.enabled:
                    try:
                        self._sync_row(session, row, force=False)
                    except Exception:
                        logger.exception(f"Syncing git repository {row.name} failed")

    async def run(self) -> None:
        """Sync every repository now, then every `poll_interval_seconds`. Started with the API."""
        while True:
            try:
                await asyncio.to_thread(self.sync_all)
            except Exception:
                logger.exception("Syncing git repositories failed")
            await asyncio.sleep(self.settings.poll_interval_seconds)

    def _sync_row(self, session, row: GitRepositoryRow, force: bool) -> None:
        source = tuple(getattr(row, field) for field in _SOURCE_FIELDS)
        row.last_checked_at = datetime.now(UTC)
        try:
            auth = self._auth(row)
        except GitError as exc:
            self._failed(session, row, str(exc))
            return
        try:
            ca_file = self._ca_file(row)
            commit = self.git.remote_commit(row.url, row.branch, auth, ca_file)
        except (GitError, OSError) as exc:
            # Unreachable: keep what is loaded. A process that has nothing yet, just started, loads the
            # checkout that the last run left, if it is of these same settings.
            if not self.compiler.has_source(self._key(row.id)):
                self._load_last_checkout(row, source)
            self._failed(session, row, f"Could not reach the repository: {exc}")
            return

        if not force and self._fetched.get(row.id) == (source, commit):
            session.add(row)
            session.commit()
            return

        try:
            with self._checkout_lock(row.id):
                commit = self.git.checkout(row.url, row.branch, auth, self._checkout_dir(row.id), ca_file)
                self._fetched[row.id] = (source, commit)
                maps = self._load(row)
        except (GitError, ConfigMapLoadError, OSError) as exc:
            self._failed(session, row, str(exc))
            return

        self.compiler.set_source(self._key(row.id), str(self._map_dir(row)), maps, row.site)
        logger.info(f"Loaded {len(maps)} ConfigMap(s) from git repository {row.name} at {commit[:12]}")
        row.commit = commit
        row.last_synced_at = datetime.now(UTC)
        row.last_error = None
        session.add(row)
        session.commit()

    def _load(self, row: GitRepositoryRow) -> list:
        directory = self._map_dir(row)
        if not directory.is_dir():
            raise ConfigMapLoadError([f"{row.path or '.'}: no such directory on branch {row.branch}"])
        return self.compiler.load_config_maps(str(directory), strict=True)

    def _load_last_checkout(self, row: GitRepositoryRow, source: tuple) -> None:
        if row.commit is None or self.git.head(self._checkout_dir(row.id)) != row.commit:
            return
        try:
            with self._checkout_lock(row.id):
                maps = self._load(row)
        except (ConfigMapLoadError, OSError):
            return
        self.compiler.set_source(self._key(row.id), str(self._map_dir(row)), maps, row.site)
        self._fetched[row.id] = (source, row.commit)
        logger.warning(f"Git repository {row.name} unreachable; loaded its last checkout at {row.commit[:12]}")

    def _failed(self, session, row: GitRepositoryRow, error: str) -> None:
        logger.warning(f"Git repository {row.name}: {error}")
        row.last_error = error
        session.add(row)
        session.commit()

    def _forget(self, repo_id: int) -> None:
        self.compiler.remove_source(self._key(repo_id))
        self._fetched.pop(repo_id, None)

    def _loaded_ids(self) -> set[int]:
        return {int(key.removeprefix("git:")) for key in self.compiler.source_keys() if key.startswith("git:")}

    # ── Helpers ──────────────────────────────────────────────────

    def response(self, row: GitRepositoryRow) -> GitRepositoryResponse:
        repository = GitRepositoryResponse.model_validate(row)
        repository.config_maps = self.compiler.source_names(self._key(row.id))
        return repository

    def _auth(self, row: GitRepositoryRow) -> GitAuth:
        method = GitAuthMethod(row.auth_method)
        if method is GitAuthMethod.HTTPS_ANONYMOUS:
            return GitAuth()
        if row.credential_id is None:
            raise GitError(f"auth_method {method} needs a credential")
        try:
            secret = self.credentials.get_secret(row.credential_id)
        except HTTPException as exc:
            raise GitError(f"Credential {row.credential_id}: {exc.detail}") from exc
        token = secret.fields.get("token")
        if not token:
            raise GitError(f"Credential {row.credential_id} has no token")
        return HttpsTokenAuth(token=token, username=row.username or "x-access-token")

    def _ca_file(self, row: GitRepositoryRow) -> Path | None:
        """The repository's CA certificates as a file git can read, or None to trust only the system's."""
        path = self.checkout_root / f"{row.id}.ca.pem"
        if not row.ca_certificate:
            path.unlink(missing_ok=True)
            return None
        self.checkout_root.mkdir(parents=True, exist_ok=True)
        if not path.is_file() or path.read_text() != row.ca_certificate:
            path.write_text(row.ca_certificate)
        return path

    @staticmethod
    def _check_ca_certificate(pem: str | None) -> None:
        if not pem:
            return
        try:
            x509.load_pem_x509_certificates(pem.encode())
        except ValueError as exc:
            raise ValueError(f"ca_certificate is not valid PEM: {exc}") from exc

    def _check_credential(self, method: GitAuthMethod, credential_id: int | None) -> None:
        wanted = GIT_AUTH_CREDENTIAL_TYPES[method]
        if wanted is None:
            return
        if credential_id is None:
            raise ValueError(f"auth_method {method} needs a credential_id")
        try:
            credential = self.credentials.get(credential_id)
        except HTTPException as exc:
            raise ValueError(f"Credential {credential_id}: {exc.detail}") from exc
        if credential.credential_type != wanted:
            raise ValueError(
                f"auth_method {method} needs a {wanted} credential; "
                f"credential {credential_id} is {credential.credential_type}"
            )

    def _check_token_credential(self, credential_id: int | None, what: str) -> None:
        if credential_id is None:
            return
        try:
            credential = self.credentials.get(credential_id)
        except HTTPException as exc:
            raise ValueError(f"Credential {credential_id}: {exc.detail}") from exc
        if credential.credential_type != "token":
            raise ValueError(
                f"the {what} is the token of a token credential; "
                f"credential {credential_id} is {credential.credential_type}"
            )

    def _check_name_free(self, session, name: str, but: int | None = None) -> None:
        existing = session.exec(select(GitRepositoryRow).where(GitRepositoryRow.name == name)).first()
        if existing is not None and existing.id != but:
            raise GitRepositoryConflict(f"A git repository named {name} already exists")

    def _row(self, session, repo_id: int) -> GitRepositoryRow:
        row = session.get(GitRepositoryRow, repo_id)
        if row is None:
            raise GitRepositoryNotFound(f"No git repository {repo_id}")
        return row

    @staticmethod
    def _key(repo_id: int) -> str:
        return f"git:{repo_id}"

    def _checkout_dir(self, repo_id: int) -> Path:
        return self.checkout_root / str(repo_id)

    def _map_dir(self, row: GitRepositoryRow) -> Path:
        return self._checkout_dir(row.id) / row.path if row.path else self._checkout_dir(row.id)

    @contextlib.contextmanager
    def _checkout_lock(self, repo_id: int):
        """Held while a checkout is changed or read, so API processes sharing a checkout_dir take turns."""
        self.checkout_root.mkdir(parents=True, exist_ok=True)
        with open(self.checkout_root / f"{repo_id}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    @contextlib.contextmanager
    def _session(self):
        session = next(self.db.get_session())
        try:
            yield session
        finally:
            session.close()
