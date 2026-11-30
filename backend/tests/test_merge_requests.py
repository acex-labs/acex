import json
import logging
import threading
from urllib.parse import parse_qs, quote, unquote, urlsplit

import httpx
import pytest
from acex.api import auth
from acex.compilers.config_compiler import ConfigCompiler
from acex.credentials.credential_manager import CredentialManager
from acex.git_sync import Git, GitHostError, GitRepositoryConflict, GitSyncManager, webhook
from acex.git_sync import gitlab as gitlab_api
from acex.models.git_repository import GitRepositoryRow
from acex.settings import GitSyncSettings
from acex_devkit.models.credential import CredentialCreate
from acex_devkit.models.git_repository import GitRepositoryCreate, GitRepositoryUpdate, MergeRequestCreate
from cryptography.fernet import Fernet
from test_git_sync import HOOK_SECRET, PUSH, _client, _Db, _internal_ca_host, hook

TOKEN = "s3cret-merge-request-token"
URL = "https://gitlab.example.com/net/config-maps.git"
ANNA = {"Authorization": "Bearer anna"}

NTP = """from acex.config_map import ConfigMap


class Ntp(ConfigMap):
    def compile(self, context):
        pass


ntp = Ntp()
"""


class _FakeGitLab:
    """GitLab's answers for one project, as far as a merge request needs them. Keeps what it was sent."""

    def __init__(self, project="net/config-maps", token=TOKEN, page_size=100):
        self.project = project
        self.token = token
        self.page_size = page_size
        self.branches = {"main": {"README.md": "# maps\n", "got/ntp.py": NTP, "sto/vlan.py": NTP}}
        self.commits = []
        self.merge_requests = []
        #: Every merge request of the project as GitLab lists it, opened through the API or by hand.
        self.known = []
        #: The name of the token's own user, who opens what is sent through the API.
        self.user = "acex-merge-requests"
        self.requests = []
        #: Answers to give instead of the usual one, by what is asked for: "tree", "files", "commits",
        #: "merge_requests" or "branches".
        self.instead = {}

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def sent(self, method: str, what: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == method and f"/{what}" in r.url.raw_path.decode()]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("private-token") != self.token:
            return httpx.Response(401, json={"message": "401 Unauthorized"})
        raw = urlsplit(request.url.raw_path.decode())
        root = f"/api/v4/projects/{quote(self.project, safe='')}/"
        if not raw.path.startswith(root):
            return httpx.Response(404, json={"message": "404 Project Not Found"})
        asked = raw.path.removeprefix(root).removeprefix("repository/")
        what, _, rest = asked.partition("/")
        if what in self.instead:
            return self.instead[what]
        query = {name: values[0] for name, values in parse_qs(raw.query).items()}
        return getattr(self, f"_{what}")(request, unquote(rest), query)

    def _tree(self, request, _, query):
        files = self.branches.get(query["ref"])
        if files is None:
            return httpx.Response(404, json={"message": "404 Tree Not Found"})
        directories = {"/".join(path.split("/")[:depth]) for path in files for depth in range(1, path.count("/") + 1)}
        entries = sorted([(d, "tree") for d in directories] + [(f, "blob") for f in files])
        start = int(query.get("page_token", 0))
        page = [{"path": path, "name": path.rsplit("/", 1)[-1], "type": kind} for path, kind in entries]
        headers = {}
        if start + self.page_size < len(entries):
            following = request.url.copy_merge_params({"page_token": str(start + self.page_size)})
            headers["link"] = f'<{following}>; rel="next"'
        return httpx.Response(200, json=page[start : start + self.page_size], headers=headers)

    def _files(self, request, path, query):
        return httpx.Response(200 if path in self.branches.get(query["ref"], {}) else 404)

    def _commits(self, request, _, query):
        body = json.loads(request.content)
        if body["branch"] in self.branches:
            return httpx.Response(400, json={"message": f"A branch called '{body['branch']}' already exists."})
        if body["start_branch"] not in self.branches:
            return httpx.Response(400, json={"message": "You can only create or edit files when you are on a branch"})
        files = dict(self.branches[body["start_branch"]])
        for action in body["actions"]:
            if (action["action"] == "create") == (action["file_path"] in files):
                exists = "already exists" if action["action"] == "create" else "doesn't exist"
                return httpx.Response(400, json={"message": f"A file with this name {exists}"})
            files[action["file_path"]] = action["content"]
        self.branches[body["branch"]] = files
        self.commits.append(body)
        return httpx.Response(201, json={"id": "c0ffee"})

    def opened(self, title, source="feature", target="main", author="Nora Lind", description="", **more) -> dict:
        """A merge request as GitLab lists it. Called here for one that somebody opened by hand."""
        number = len(self.known) + 1
        entry = {
            "iid": number,
            "id": 4000 + number,
            "title": title,
            "state": "opened",
            "web_url": f"https://gitlab.example.com/{self.project}/-/merge_requests/{number}",
            "source_branch": source,
            "target_branch": target,
            "description": description,
            "draft": False,
            "has_conflicts": False,
            "merge_status": "can_be_merged",
            "created_at": f"2026-11-30T10:{number:02}:00.000Z",
            "author": {"name": author, "username": author.lower().replace(" ", ".")},
            **more,
        }
        self.known.append(entry)
        return entry

    def _merge_requests(self, request, _, query):
        if request.method == "GET":
            found = [
                entry
                for entry in self.known
                if entry["state"] == query["state"] and entry["target_branch"] == query["target_branch"]
            ]
            found.sort(key=lambda entry: entry["created_at"], reverse=query["sort"] == "desc")
            page = int(query.get("page", 1))
            start = (page - 1) * self.page_size
            headers = {}
            if start + self.page_size < len(found):
                headers["link"] = f'<{request.url.copy_merge_params({"page": str(page + 1)})}>; rel="next"'
            return httpx.Response(200, json=found[start : start + self.page_size], headers=headers)
        body = json.loads(request.content)
        self.merge_requests.append(body)
        entry = self.opened(
            body["title"],
            body["source_branch"],
            body["target_branch"],
            author=self.user,
            description=body["description"],
        )
        return httpx.Response(201, json={"iid": entry["iid"], "id": entry["id"], "web_url": entry["web_url"]})

    def _branches(self, request, name, query):
        self.branches.pop(name, None)
        return httpx.Response(204)


@pytest.fixture
def gitlab():
    return _FakeGitLab()


@pytest.fixture
def env(tmp_path, gitlab):
    db = _Db()
    credentials = CredentialManager(db, Fernet.generate_key().decode())
    manager = GitSyncManager(
        db,
        ConfigCompiler(db),
        credentials,
        GitSyncSettings(checkout_dir=str(tmp_path / "checkouts")),
        # git may not leave the machine here: the sync of an added repository fails at once and is not what is tested.
        git=Git(allowed_protocols=("file",)),
        http_transport=gitlab.transport(),
    )
    return manager, credentials


def repository(env, name="maps", url=URL, token=TOKEN, **fields):
    manager, credentials = env
    credential = credentials.create(
        CredentialCreate(name=f"{name}-merge-requests", credential_type="token", fields={"token": token})
    )
    payload = GitRepositoryCreate(
        name=name, url=url, auth_method="https_anonymous", merge_request_credential_id=credential.id, **fields
    )
    return manager.create(payload, created_by="admin")


def send(client, repo, **fields):
    body = {"path": "got/banner.py", "content": NTP, "title": "Add the banner of got", **fields}
    return client.post(f"/api/v1/git_repositories/{repo.id}/merge_requests", json=body, headers=ANNA)


def test_a_file_is_sent_as_a_merge_request_into_the_branch_the_repository_follows(env, gitlab, monkeypatch):
    repo = repository(env)

    response = send(_client(env, monkeypatch), repo, description="NTP as it runs on the core switch.")

    assert response.status_code == 201
    sent = response.json()
    assert sent["url"] == "https://gitlab.example.com/net/config-maps/-/merge_requests/1"
    assert sent["number"] == 1
    assert sent["target_branch"] == "main"
    assert sent["path"] == "got/banner.py"
    branch = sent["source_branch"]
    assert branch.startswith("acex/banner-")

    assert gitlab.branches[branch]["got/banner.py"] == NTP
    assert "got/banner.py" not in gitlab.branches["main"]
    (commit,) = gitlab.commits
    assert commit["start_branch"] == "main"
    assert commit["commit_message"] == "Add the banner of got"
    assert commit["actions"] == [{"action": "create", "file_path": "got/banner.py", "content": NTP}]
    (merge_request,) = gitlab.merge_requests
    assert merge_request == {
        "source_branch": branch,
        "target_branch": "main",
        "title": "Add the banner of got",
        "description": "NTP as it runs on the core switch.\n\nSent from ACEX by anna.",
        "remove_source_branch": True,
    }


def test_a_merge_request_goes_into_the_branch_the_repository_follows_not_the_default_one(env, gitlab, monkeypatch):
    gitlab.branches["stage"] = {"README.md": "# stage\n"}
    repo = repository(env, branch="stage")

    # main has this file and stage does not: it is new to the branch that is followed.
    response = send(_client(env, monkeypatch), repo, path="got/ntp.py")

    assert response.status_code == 201
    sent = response.json()
    assert sent["target_branch"] == "stage"
    assert gitlab.commits[0]["start_branch"] == "stage"
    assert gitlab.commits[0]["actions"][0]["action"] == "create"
    assert gitlab.merge_requests[0]["target_branch"] == "stage"
    assert set(gitlab.branches[sent["source_branch"]]) == {"README.md", "got/ntp.py"}


def test_every_merge_request_gets_a_branch_of_its_own_named_after_the_file(env, gitlab, monkeypatch):
    repo = repository(env)
    client = _client(env, monkeypatch)

    first = send(client, repo, path="got/Banner Ä.py").json()["source_branch"]
    second = send(client, repo, path="sto/Banner Ä.py").json()["source_branch"]

    assert first.startswith("acex/banner-")
    assert second.startswith("acex/banner-")
    assert first != second
    assert len(gitlab.merge_requests) == 2


def test_the_commit_is_written_in_the_senders_name_when_the_token_carries_an_address(env, gitlab, monkeypatch):
    repo = repository(env)
    client = _client(env, monkeypatch)
    claims = {"sub": "u-17", "preferred_username": "anna", "name": "Anna Berg", "email": "anna@example.com"}
    monkeypatch.setattr(auth, "_decode", lambda token, force_jwks_refresh=False: claims)

    assert send(client, repo).status_code == 201

    assert gitlab.commits[0]["author_name"] == "Anna Berg"
    assert gitlab.commits[0]["author_email"] == "anna@example.com"
    assert gitlab.merge_requests[0]["description"] == "Sent from ACEX by anna."


def test_the_commit_is_the_tokens_own_when_the_sender_has_no_address(env, gitlab, monkeypatch):
    repo = repository(env)

    assert send(_client(env, monkeypatch), repo).status_code == 201

    assert "author_name" not in gitlab.commits[0]
    assert "author_email" not in gitlab.commits[0]


def test_a_file_that_is_already_there_is_refused_and_nothing_is_written(env, gitlab, monkeypatch):
    repo = repository(env)

    response = send(_client(env, monkeypatch), repo, path="got/ntp.py")

    assert response.status_code == 409
    assert response.json()["detail"] == "got/ntp.py is already on main: send replace to change it"
    assert list(gitlab.branches) == ["main"]
    assert gitlab.commits == []
    assert gitlab.merge_requests == []


def test_a_file_that_is_already_there_is_changed_when_it_is_to_be_replaced(env, gitlab, monkeypatch):
    repo = repository(env)
    changed = NTP + "\n# changed\n"

    response = send(_client(env, monkeypatch), repo, path="got/ntp.py", content=changed, replace=True)

    assert response.status_code == 201
    assert gitlab.commits[0]["actions"] == [{"action": "update", "file_path": "got/ntp.py", "content": changed}]
    assert gitlab.branches["main"]["got/ntp.py"] == NTP


def test_replace_adds_the_file_when_the_path_is_free(env, gitlab, monkeypatch):
    repo = repository(env)

    response = send(_client(env, monkeypatch), repo, replace=True)

    assert response.status_code == 201
    assert gitlab.commits[0]["actions"][0]["action"] == "create"


def test_the_file_is_looked_for_on_the_followed_branch_by_its_whole_path(env, gitlab, monkeypatch):
    repo = repository(env)

    send(_client(env, monkeypatch), repo, path="got lab/ntp server.py")

    (looked,) = gitlab.sent("HEAD", "repository/files/")
    assert (
        looked.url.raw_path
        == b"/api/v4/projects/net%2Fconfig-maps/repository/files/got%20lab%2Fntp%20server.py?ref=main"
    )


@pytest.mark.parametrize(
    ("content", "why"),
    [
        ("class Ntp(ConfigMap:\n    pass\n", "line 1"),
        ("x = 1\n  y = 2\n", "line 2"),
    ],
)
def test_a_file_that_is_not_python_is_refused_before_the_git_host_is_asked(env, gitlab, monkeypatch, content, why):
    repo = repository(env)

    response = send(_client(env, monkeypatch), repo, content=content)

    assert response.status_code == 422
    assert response.json()["detail"].startswith(f"The file is not Python that can be read: {why}")
    assert gitlab.requests == []


@pytest.mark.parametrize(
    "path", ["/etc/passwd.py", "../outside.py", "a/../../b.py", ".git/hooks/x.py", "got/notes.txt", "got/", ""]
)
def test_the_path_is_a_python_file_inside_the_repository(env, gitlab, monkeypatch, path):
    repo = repository(env)

    response = send(_client(env, monkeypatch), repo, path=path)

    assert response.status_code == 422
    assert gitlab.requests == []


@pytest.mark.parametrize("field", ["content", "title"])
def test_a_merge_request_needs_a_file_and_a_title(env, gitlab, monkeypatch, field):
    repo = repository(env)

    assert send(_client(env, monkeypatch), repo, **{field: ""}).status_code == 422
    assert gitlab.requests == []


def test_a_repository_without_a_merge_request_token_sends_nothing(env, gitlab, monkeypatch):
    manager, credentials = env
    plain = manager.create(
        GitRepositoryCreate(name="plain", url=URL, auth_method="https_anonymous"), created_by="admin"
    )
    client = _client(env, monkeypatch)

    response = send(client, plain)

    assert response.status_code == 409
    assert response.json()["detail"] == "Git repository plain has no merge request token"
    assert client.get(f"/api/v1/git_repositories/{plain.id}/tree", headers=ANNA).status_code == 409
    assert gitlab.requests == []


def test_a_merge_request_token_that_has_been_deleted_sends_nothing(env, gitlab, monkeypatch):
    manager, credentials = env
    repo = repository(env)
    credentials.delete(repo.merge_request_credential_id)

    response = send(_client(env, monkeypatch), repo)

    assert response.status_code == 409
    assert f"Credential {repo.merge_request_credential_id}" in response.json()["detail"]
    assert gitlab.requests == []


def test_an_unknown_repository_is_not_found(env, gitlab, monkeypatch):
    client = _client(env, monkeypatch)

    assert client.post("/api/v1/git_repositories/999/merge_requests", json={}, headers=ANNA).status_code == 422
    body = {"path": "a.py", "content": NTP, "title": "Add a"}
    assert client.post("/api/v1/git_repositories/999/merge_requests", json=body, headers=ANNA).status_code == 404
    assert client.get("/api/v1/git_repositories/999/tree", headers=ANNA).status_code == 404


def test_merge_requests_are_for_signed_in_users(env, gitlab, monkeypatch):
    repo = repository(env)
    client = _client(env, monkeypatch)
    body = {"path": "a.py", "content": NTP, "title": "Add a"}

    assert client.post(f"/api/v1/git_repositories/{repo.id}/merge_requests", json=body).status_code == 401
    assert client.get(f"/api/v1/git_repositories/{repo.id}/tree").status_code == 401
    assert gitlab.requests == []


def test_the_merge_request_token_is_the_token_of_a_token_credential(env):
    manager, credentials = env
    login = credentials.create(
        CredentialCreate(name="login", credential_type="userpass", fields={"username": "u", "password": "p"})
    )
    plain = GitRepositoryCreate(name="maps", url=URL, auth_method="https_anonymous")

    with pytest.raises(ValueError, match="merge request token is the token of a token credential"):
        manager.create(plain.model_copy(update={"merge_request_credential_id": login.id}), created_by="admin")
    with pytest.raises(ValueError, match="Credential 999"):
        manager.create(plain.model_copy(update={"merge_request_credential_id": 999}), created_by="admin")

    repo = manager.create(plain, created_by="admin")
    with pytest.raises(ValueError, match="merge request token is the token of a token credential"):
        manager.update(repo.id, GitRepositoryUpdate(merge_request_credential_id=login.id), updated_by="admin")


def test_the_merge_request_token_is_set_and_taken_away_by_an_update(env, gitlab, monkeypatch):
    manager, credentials = env
    repo = repository(env)
    client = _client(env, monkeypatch)

    kept = manager.update(repo.id, GitRepositoryUpdate(site="got"), updated_by="admin")
    assert kept.merge_request_credential_id == repo.merge_request_credential_id

    cleared = manager.update(repo.id, GitRepositoryUpdate(merge_request_credential_id=None), updated_by="admin")
    assert cleared.merge_request_credential_id is None
    assert send(client, repo).status_code == 409

    manager.update(
        repo.id, GitRepositoryUpdate(merge_request_credential_id=repo.merge_request_credential_id), updated_by="admin"
    )
    assert send(client, repo).status_code == 201


def test_the_token_goes_to_the_repositorys_host_in_a_header_and_is_never_returned(env, gitlab, monkeypatch, caplog):
    repo = repository(env)
    client = _client(env, monkeypatch)

    with caplog.at_level(logging.DEBUG):
        sent = send(client, repo)
        tree = client.get(f"/api/v1/git_repositories/{repo.id}/tree", headers=ANNA)
        shown = client.get(f"/api/v1/git_repositories/{repo.id}", headers=ANNA)

    assert gitlab.requests
    for request in gitlab.requests:
        assert request.url.host == "gitlab.example.com"
        assert request.url.scheme == "https"
        assert request.headers["private-token"] == TOKEN
        assert TOKEN not in str(request.url)
        assert TOKEN not in request.content.decode()
    assert shown.json()["merge_request_credential_id"] == repo.merge_request_credential_id
    for answer in (sent, tree, shown):
        assert TOKEN not in answer.text
    assert TOKEN not in caplog.text
    assert "merge request 1 sent by anna for got/banner.py" in caplog.text


@pytest.mark.parametrize(
    ("instead", "said"),
    [
        (
            httpx.Response(403, json={"message": "403 Forbidden"}),
            "GitLab at gitlab.example.com did not let the token commit the file to a new branch: "
            "it needs the scope api and at least the role Developer in net/config-maps",
        ),
        (
            httpx.Response(400, json={"message": "Branch name is invalid"}),
            "GitLab at gitlab.example.com would not commit the file to a new branch (400): Branch name is invalid",
        ),
        (
            httpx.Response(400, json={"message": {"base": ["Commit message is too long", "Try again"]}}),
            "GitLab at gitlab.example.com would not commit the file to a new branch (400): "
            "base: Commit message is too long, Try again",
        ),
        (
            httpx.Response(500, text="<html>Whoops</html>"),
            "GitLab at gitlab.example.com would not commit the file to a new branch (500)",
        ),
    ],
)
def test_what_gitlab_refuses_is_passed_on_in_its_own_words(env, gitlab, monkeypatch, instead, said):
    repo = repository(env)
    gitlab.instead["commits"] = instead

    response = send(_client(env, monkeypatch), repo)

    assert response.status_code == 502
    assert response.json()["detail"] == said
    assert gitlab.merge_requests == []


def test_a_wrong_token_is_said_to_be_wrong(env, gitlab, monkeypatch):
    repo = repository(env, token="s3cret-revoked-token")
    client = _client(env, monkeypatch)
    wrong = "GitLab at gitlab.example.com refused the token: it is wrong, revoked or has expired"

    sent = send(client, repo)
    tree = client.get(f"/api/v1/git_repositories/{repo.id}/tree", headers=ANNA)

    assert (sent.status_code, sent.json()["detail"]) == (502, wrong)
    assert (tree.status_code, tree.json()["detail"]) == (502, wrong)
    assert "s3cret-revoked-token" not in sent.text + tree.text


def test_a_project_that_gitlab_does_not_show_the_token_is_named(env, gitlab, monkeypatch):
    repo = repository(env, url="https://gitlab.example.com/net/other.git")
    client = _client(env, monkeypatch)
    missing = (
        "gitlab.example.com has no GitLab project net/other that the token can see (404). "
        "Merge requests are sent to GitLab only"
    )

    sent = send(client, repo)
    tree = client.get(f"/api/v1/git_repositories/{repo.id}/tree", headers=ANNA)

    assert (sent.status_code, sent.json()["detail"]) == (502, missing)
    assert (tree.status_code, tree.json()["detail"]) == (502, missing)


def test_a_host_that_is_not_gitlab_is_said_not_to_answer_as_gitlab(env, gitlab, monkeypatch):
    repo = repository(env)
    gitlab.instead["tree"] = httpx.Response(200, text="<html>Sign in</html>")
    gitlab.instead["merge_requests"] = httpx.Response(200, json=[])
    client = _client(env, monkeypatch)
    not_gitlab = "gitlab.example.com did not answer as GitLab does: merge requests are sent to GitLab only"

    tree = client.get(f"/api/v1/git_repositories/{repo.id}/tree", headers=ANNA)
    sent = send(client, repo)

    assert (tree.status_code, tree.json()["detail"]) == (502, not_gitlab)
    assert (sent.status_code, sent.json()["detail"]) == (502, not_gitlab)


def test_a_merge_request_that_cannot_be_opened_leaves_no_branch_behind(env, gitlab, monkeypatch):
    repo = repository(env)
    gitlab.instead["merge_requests"] = httpx.Response(409, json={"message": ["Another open merge request exists"]})

    response = send(_client(env, monkeypatch), repo)

    assert response.status_code == 502
    assert response.json()["detail"] == (
        "GitLab at gitlab.example.com would not open the merge request (409): Another open merge request exists"
    )
    assert len(gitlab.commits) == 1
    assert list(gitlab.branches) == ["main"]
    (removed,) = gitlab.sent("DELETE", "repository/branches/")
    assert removed.url.raw_path.startswith(b"/api/v4/projects/net%2Fconfig-maps/repository/branches/acex%2Fbanner-")


def test_a_host_that_cannot_be_reached_says_so(env, monkeypatch):
    manager, credentials = env

    def unreachable(request):
        raise httpx.ConnectError("[Errno 61] Connection refused")

    manager._http_transport = httpx.MockTransport(unreachable)
    repo = repository(env)
    client = _client(env, monkeypatch)
    said = "Could not reach GitLab at gitlab.example.com: [Errno 61] Connection refused"

    sent = send(client, repo)
    tree = client.get(f"/api/v1/git_repositories/{repo.id}/tree", headers=ANNA)

    assert (sent.status_code, sent.json()["detail"]) == (502, said)
    assert (tree.status_code, tree.json()["detail"]) == (502, said)


def test_the_tree_lists_every_directory_and_file_of_the_followed_branch(env, gitlab, monkeypatch):
    gitlab.page_size = 2
    gitlab.branches["main"]["got/access/vlan.py"] = NTP
    gitlab.branches["other"] = {"elsewhere.py": NTP}
    repo = repository(env)

    response = _client(env, monkeypatch).get(f"/api/v1/git_repositories/{repo.id}/tree", headers=ANNA)

    assert response.status_code == 200
    assert response.json() == {
        "branch": "main",
        "directories": ["got", "got/access", "sto"],
        "files": ["README.md", "got/access/vlan.py", "got/ntp.py", "sto/vlan.py"],
        "truncated": False,
    }
    pages = gitlab.sent("GET", "repository/tree")
    assert len(pages) == 4
    assert pages[0].url.params["ref"] == "main"
    assert pages[0].url.params["recursive"] == "true"


def test_a_tree_that_is_too_large_is_cut_short_and_says_so(env, gitlab, monkeypatch):
    gitlab.page_size = 1
    monkeypatch.setattr(gitlab_api, "_MAX_PAGES", 3)
    repo = repository(env)

    tree = _client(env, monkeypatch).get(f"/api/v1/git_repositories/{repo.id}/tree", headers=ANNA).json()

    assert tree["truncated"] is True
    assert len(tree["directories"]) + len(tree["files"]) == 3
    assert len(gitlab.sent("GET", "repository/tree")) == 3


def test_the_next_page_is_never_asked_of_another_host(env, gitlab, monkeypatch):
    elsewhere = '<https://gitlab.example.com.evil.example.net/api/v4/projects/1/repository/tree?page=2>; rel="next"'
    gitlab.instead["tree"] = httpx.Response(200, json=[{"path": "got", "type": "tree"}], headers={"link": elsewhere})
    repo = repository(env)

    tree = _client(env, monkeypatch).get(f"/api/v1/git_repositories/{repo.id}/tree", headers=ANNA).json()

    assert tree == {"branch": "main", "directories": ["got"], "files": [], "truncated": True}
    assert [request.url.host for request in gitlab.requests] == ["gitlab.example.com"]


def test_a_branch_that_the_git_host_does_not_have_is_named(env, gitlab, monkeypatch):
    repo = repository(env, branch="gone")
    client = _client(env, monkeypatch)

    tree = client.get(f"/api/v1/git_repositories/{repo.id}/tree", headers=ANNA)
    sent = send(client, repo)

    assert (tree.status_code, tree.json()["detail"]) == (
        502,
        "GitLab at gitlab.example.com has no branch gone in net/config-maps",
    )
    assert sent.status_code == 502
    assert "You can only create or edit files when you are on a branch" in sent.json()["detail"]


@pytest.mark.parametrize(
    ("url", "host", "project"),
    [
        ("https://gitlab.example.com/net/config-maps.git", "gitlab.example.com", b"net%2Fconfig-maps"),
        ("https://gitlab.example.com/net/config-maps", "gitlab.example.com", b"net%2Fconfig-maps"),
        ("https://gitlab.example.com/net/config-maps/", "gitlab.example.com", b"net%2Fconfig-maps"),
        (
            "https://gitlab.example.com:8443/customers/acme/site-1.git",
            "gitlab.example.com",
            b"customers%2Facme%2Fsite-1",
        ),
    ],
)
def test_the_project_is_the_one_the_repositorys_url_names(url, host, project):
    asked = []

    def answer(request):
        asked.append(request)
        return httpx.Response(200, json=[])

    with gitlab_api.GitLab(url, TOKEN, transport=httpx.MockTransport(answer)) as api:
        assert api.tree("main") == ([], [], False)

    assert asked[0].url.host == host
    assert asked[0].url.port == (8443 if ":8443" in url else None)
    assert asked[0].url.raw_path.startswith(b"/api/v4/projects/" + project + b"/repository/tree?")


def test_a_url_without_a_project_is_refused():
    with pytest.raises(GitHostError, match="names no project"):
        gitlab_api.GitLab("https://gitlab.example.com/", TOKEN)


def test_a_gitlab_signed_by_an_internal_ca_is_trusted_with_the_repositorys_ca_certificate(tmp_path):
    db = _Db()
    credentials = CredentialManager(db, Fernet.generate_key().decode())
    settings = GitSyncSettings(checkout_dir=str(tmp_path / "checkouts"))
    manager = GitSyncManager(db, ConfigCompiler(db), credentials, settings, git=Git(allowed_protocols=("file",)))
    listing = tmp_path / "www" / "api" / "v4" / "projects" / "net" / "maps" / "repository" / "tree"
    listing.parent.mkdir(parents=True)
    listing.write_text(json.dumps([{"path": "got", "type": "tree"}, {"path": "got/ntp.py", "type": "blob"}]))
    ca_pem, server = _internal_ca_host(tmp_path)
    try:
        repo = repository((manager, credentials), url=f"https://127.0.0.1:{server.server_port}/net/maps.git")

        with pytest.raises(GitHostError, match="Could not reach GitLab at 127.0.0.1.*certificate"):
            manager.tree(repo.id)

        manager.update(repo.id, GitRepositoryUpdate(ca_certificate=ca_pem), updated_by="admin")
        tree = manager.tree(repo.id)
        assert (tree.directories, tree.files) == (["got"], ["got/ntp.py"])
    finally:
        server.shutdown()


def test_the_manager_refuses_as_the_api_does(env, gitlab):
    manager, credentials = env
    repo = repository(env)
    there = MergeRequestCreate(path="got/ntp.py", content=NTP, title="Add NTP")

    with pytest.raises(GitRepositoryConflict, match="already on main"):
        manager.merge_request(repo.id, there, sent_by="anna")
    with pytest.raises(ValueError, match="not Python that can be read"):
        manager.merge_request(repo.id, there.model_copy(update={"content": "def broken(:\n"}), sent_by="anna")


# The merge requests that wait: what a page shows so that somebody knows there is one to merge, and for which site.

WAITING = "/api/v1/git_repositories/merge_requests"
WHEN = "2026-11-30T10:00:00Z"


def waiting(client):
    response = client.get(WAITING, headers=ANNA)
    assert response.status_code == 200, response.text
    return response.json()


def asked(gitlab) -> list[dict]:
    """What GitLab was asked each time its merge requests were listed."""
    return [dict(request.url.params) for request in gitlab.sent("GET", "merge_requests")]


@pytest.fixture
def clock(env):
    """The manager's clock, stopped: it moves when a test moves it."""
    manager, _ = env
    now = [1000.0]
    manager._clock = lambda: now[0]
    return now


def test_one_sent_from_acex_waits_with_its_repository_its_site_and_its_sender(env, gitlab, monkeypatch):
    repo = repository(env, site="got")
    client = _client(env, monkeypatch)
    sent = send(client, repo, description="NTP as it runs on the core switch.").json()

    listed = waiting(client)

    assert listed == {
        "items": [
            {
                "repository_id": repo.id,
                "repository": "maps",
                "site": "got",
                "number": 1,
                "url": "https://gitlab.example.com/net/config-maps/-/merge_requests/1",
                "title": "Add the banner of got",
                "source_branch": sent["source_branch"],
                "target_branch": "main",
                "author": "acex-merge-requests",
                "sent_by": "anna",
                "has_conflicts": False,
                "created_at": "2026-11-30T10:01:00Z",
            }
        ],
        "errors": [],
        "truncated": False,
    }


def test_one_opened_by_hand_on_the_git_host_waits_too_and_names_no_sender(env, gitlab, monkeypatch):
    repo = repository(env)
    gitlab.opened("Add VLAN 30", source="vlan-30", description="For the new floor.")

    (one,) = waiting(_client(env, monkeypatch))["items"]

    assert (one["title"], one["author"], one["sent_by"], one["site"]) == ("Add VLAN 30", "Nora Lind", None, None)
    assert (one["repository_id"], one["source_branch"], one["target_branch"]) == (repo.id, "vlan-30", "main")


@pytest.mark.parametrize(
    ("description", "sender"),
    [
        ("Sent from ACEX by anna.", "anna"),
        ("Why.\n\nSent from ACEX by anna.berg@example.com.\n", "anna.berg@example.com"),
        ("Sent from ACEX by anna.\n\nChanged by hand afterwards.", None),
        ("Sent from ACEX by .", None),
        ("Sent from ACEX by anna", None),
        ("sent from acex by anna", None),
        ("", None),
    ],
)
def test_the_sender_is_read_from_the_last_line_that_acex_wrote(env, gitlab, monkeypatch, description, sender):
    repository(env)
    gitlab.opened("Add VLAN 30", description=description)

    assert waiting(_client(env, monkeypatch))["items"][0]["sent_by"] == sender


def test_only_those_that_are_open_into_the_followed_branch_wait(env, gitlab, monkeypatch):
    repository(env, branch="stage")
    gitlab.branches["stage"] = {"README.md": "# stage\n"}
    gitlab.opened("Into another branch", target="main")
    gitlab.opened("Merged already", target="stage")["state"] = "merged"
    gitlab.opened("Closed", target="stage")["state"] = "closed"
    gitlab.opened("Still waiting", target="stage")

    listed = waiting(_client(env, monkeypatch))

    assert [one["title"] for one in listed["items"]] == ["Still waiting"]
    assert asked(gitlab) == [
        {
            "state": "opened",
            "target_branch": "stage",
            "order_by": "created_at",
            "sort": "desc",
            "per_page": "100",
            "with_merge_status_recheck": "true",
        }
    ]


def test_one_that_cannot_be_merged_as_it_is_says_so(env, gitlab, monkeypatch):
    repository(env)
    gitlab.opened("Add VLAN 30")
    gitlab.opened("Change the banner", has_conflicts=True, merge_status="cannot_be_merged")

    by_title = {one["title"]: one["has_conflicts"] for one in waiting(_client(env, monkeypatch))["items"]}

    assert by_title == {"Add VLAN 30": False, "Change the banner": True}


def test_the_newest_is_first_whichever_repository_it_is_in(env, gitlab, monkeypatch):
    gitlab.branches["stage"] = {"README.md": "# stage\n"}
    repository(env, name="prod-maps", site="got")
    repository(env, name="stage-maps", branch="stage", site="sto")
    gitlab.opened("First, into main", target="main")
    gitlab.opened("Second, into stage", target="stage")
    gitlab.opened("Third, into main", target="main")

    items = waiting(_client(env, monkeypatch))["items"]

    assert [(one["title"], one["repository"], one["site"]) for one in items] == [
        ("Third, into main", "prod-maps", "got"),
        ("Second, into stage", "stage-maps", "sto"),
        ("First, into main", "prod-maps", "got"),
    ]


def test_a_repository_that_is_disabled_or_has_no_merge_request_token_is_not_asked(env, gitlab, monkeypatch):
    manager, _ = env
    repository(env, name="off", enabled=False)
    manager.create(GitRepositoryCreate(name="read-only", url=URL, auth_method="https_anonymous"), created_by="admin")
    gitlab.opened("Add VLAN 30")

    assert waiting(_client(env, monkeypatch)) == {"items": [], "errors": [], "truncated": False}
    assert asked(gitlab) == []


def test_a_host_that_cannot_be_asked_is_named_and_the_others_are_answered(env, gitlab, monkeypatch):
    repository(env, name="good")
    bad = repository(env, name="expired", token="a-token-that-has-expired")
    gitlab.opened("Add VLAN 30")

    listed = waiting(_client(env, monkeypatch))

    assert [one["repository"] for one in listed["items"]] == ["good"]
    assert listed["errors"] == [
        {
            "repository_id": bad.id,
            "repository": "expired",
            "error": "GitLab at gitlab.example.com refused the token: it is wrong, revoked or has expired",
        }
    ]


def test_a_credential_that_is_gone_is_an_error_of_that_repository_only(env, gitlab, monkeypatch):
    manager, credentials = env
    repository(env, name="good")
    orphan = repository(env, name="orphan")
    credentials.delete(orphan.merge_request_credential_id)
    gitlab.opened("Add VLAN 30")

    listed = waiting(_client(env, monkeypatch))

    assert [one["repository"] for one in listed["items"]] == ["good"]
    assert [(error["repository"], error["error"][:13]) for error in listed["errors"]] == [("orphan", "Credential 2:")]


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.Response(200, json={"not": "a list"}), "did not answer as GitLab does"),
        (httpx.Response(200, json=[{"title": "no number"}]), "did not list merge requests as GitLab does"),
        (httpx.Response(200, json=["text"]), "did not list merge requests as GitLab does"),
        (httpx.Response(200, json=[{"iid": 1, "web_url": "https://u", "created_at": "soon"}]), "did not list merge"),
        (httpx.Response(200, json=[{"iid": 1, "web_url": "javascript:alert(1)", "created_at": WHEN}]), "did not list"),
        (
            httpx.Response(200, json=[{"iid": 1, "web_url": "/net/maps/-/merge_requests/1", "created_at": WHEN}]),
            "did not",
        ),
        (httpx.Response(200, json=[{"iid": 1, "web_url": 5, "created_at": WHEN}]), "did not list merge requests"),
        (httpx.Response(200, text="<html>Sign in</html>"), "did not answer as GitLab does"),
        (httpx.Response(403, json={"message": "403 Forbidden"}), "did not let the token list the merge requests"),
        (httpx.Response(500, json={"message": f"boom with {TOKEN}"}), "would not list the merge requests (500): boom"),
    ],
)
def test_an_answer_that_is_not_a_list_of_merge_requests_is_an_error_and_keeps_the_token(
    env, gitlab, monkeypatch, answer, error
):
    repository(env)
    gitlab.instead["merge_requests"] = answer

    listed = waiting(_client(env, monkeypatch))

    assert listed["items"] == []
    (failed,) = listed["errors"]
    assert error in failed["error"]
    assert TOKEN not in json.dumps(listed)


def test_a_host_that_does_not_answer_is_an_error_too(env, gitlab, monkeypatch):
    manager, _ = env
    repository(env)

    def unreachable(request):
        raise httpx.ConnectTimeout("timed out")

    manager._http_transport = httpx.MockTransport(unreachable)

    (failed,) = waiting(_client(env, monkeypatch))["errors"]

    assert failed["error"] == "Could not reach GitLab at gitlab.example.com: timed out"


def test_more_than_the_host_lists_at_once_is_said_to_be_cut_short(env, monkeypatch, tmp_path):
    gitlab = _FakeGitLab(page_size=2)
    db = _Db()
    credentials = CredentialManager(db, Fernet.generate_key().decode())
    settings = GitSyncSettings(checkout_dir=str(tmp_path / "pages"))
    manager = GitSyncManager(
        db,
        ConfigCompiler(db),
        credentials,
        settings,
        git=Git(allowed_protocols=("file",)),
        http_transport=gitlab.transport(),
    )
    repository((manager, credentials))
    for number in range(3):
        gitlab.opened(f"Change {number}")

    listed = waiting(_client((manager, credentials), monkeypatch))

    assert [one["title"] for one in listed["items"]] == ["Change 2", "Change 1"]
    assert listed["truncated"] is True
    assert len(asked(gitlab)) == 1


def test_the_git_host_is_asked_once_a_minute_however_often_the_list_is_read(env, gitlab, monkeypatch, clock):
    repository(env)
    client = _client(env, monkeypatch)

    for _ in range(5):
        assert waiting(client)["items"] == []
    assert len(asked(gitlab)) == 1

    # Opened by hand: ACEX hears nothing of it, and sees it when the minute is over.
    gitlab.opened("Add VLAN 30")
    clock[0] += 59.9
    assert waiting(client)["items"] == []
    clock[0] += 0.1
    assert [one["title"] for one in waiting(client)["items"]] == ["Add VLAN 30"]
    assert len(asked(gitlab)) == 2


def test_a_host_that_failed_is_not_asked_again_within_the_minute_either(env, gitlab, monkeypatch, clock):
    repository(env, token="a-token-that-has-expired")
    client = _client(env, monkeypatch)

    first, second = waiting(client), waiting(client)

    assert first == second
    assert len(first["errors"]) == 1
    assert len(gitlab.sent("GET", "merge_requests")) == 1
    clock[0] += 60
    waiting(client)
    assert len(gitlab.sent("GET", "merge_requests")) == 2


def test_one_sent_from_acex_shows_at_once(env, gitlab, monkeypatch, clock):
    repo = repository(env)
    client = _client(env, monkeypatch)
    assert waiting(client)["items"] == []

    assert send(client, repo).status_code == 201

    assert [one["title"] for one in waiting(client)["items"]] == ["Add the banner of got"]


def test_one_that_could_not_be_sent_does_not_make_the_host_be_asked_again(env, gitlab, monkeypatch, clock):
    repo = repository(env)
    client = _client(env, monkeypatch)
    waiting(client)

    assert send(client, repo, path="got/ntp.py").status_code == 409

    waiting(client)
    assert len(asked(gitlab)) == 1


@pytest.mark.parametrize("status", ["unchecked", "checking", "preparing"])
def test_one_that_gitlab_has_not_checked_yet_is_asked_about_again_within_seconds(
    env, gitlab, monkeypatch, clock, status
):
    # After the followed branch has moved GitLab does not know whether a merge request still can be merged, and
    # says that it has no conflicts until it has worked it out, which the question itself asks it to.
    repository(env)
    client = _client(env, monkeypatch)
    one = gitlab.opened("Add VLAN 30", merge_status=status)

    assert [item["has_conflicts"] for item in waiting(client)["items"]] == [False]
    one.update(merge_status="cannot_be_merged", has_conflicts=True)
    clock[0] += 4.9
    assert [item["has_conflicts"] for item in waiting(client)["items"]] == [False]
    clock[0] += 0.1
    assert [item["has_conflicts"] for item in waiting(client)["items"]] == [True]
    assert len(asked(gitlab)) == 2

    # Checked now, so the answer is used for the whole minute.
    clock[0] += 59.9
    waiting(client)
    assert len(asked(gitlab)) == 2
    clock[0] += 0.1
    waiting(client)
    assert len(asked(gitlab)) == 3


def test_a_change_that_comes_while_the_host_is_asked_makes_it_be_asked_again(env, gitlab, monkeypatch, clock):
    manager, _ = env
    repo = repository(env)
    client = _client(env, monkeypatch)

    def changed_meanwhile(request):
        answer = gitlab(request)
        # As the webhook does when a merge request is opened: the answer on its way can be from before it.
        if len(asked(gitlab)) == 1 and request.url.path.endswith("/merge_requests"):
            gitlab.opened("Add VLAN 30")
            manager.forget_merge_requests(repo.id)
        return answer

    manager._http_transport = httpx.MockTransport(changed_meanwhile)

    assert waiting(client)["items"] == []
    assert [one["title"] for one in waiting(client)["items"]] == ["Add VLAN 30"]
    waiting(client)
    assert len(asked(gitlab)) == 2


def test_the_repositories_are_asked_about_side_by_side(env, gitlab, monkeypatch):
    manager, _ = env
    repository(env, name="one")
    repository(env, name="two")
    repository(env, name="three")
    # Each question waits here until all three have been asked: one after the other, they never would be.
    together = threading.Barrier(3, timeout=3)

    def all_at_once(request):
        together.wait()
        return gitlab(request)

    manager._http_transport = httpx.MockTransport(all_at_once)

    listed = waiting(_client(env, monkeypatch))

    assert (listed["errors"], len(asked(gitlab))) == ([], 3)


def test_why_a_host_could_not_be_asked_is_logged_once_and_again_when_it_changes(
    env, gitlab, monkeypatch, clock, caplog
):
    manager, credentials = env
    repo = repository(env, token="a-token-that-has-expired")
    client = _client(env, monkeypatch)
    caplog.set_level(logging.WARNING, logger="acex.git_sync")

    def logged() -> list[str]:
        return [record.getMessage() for record in caplog.records if "merge requests could not" in record.getMessage()]

    refused = (
        f"Git repository {repo.id}: its open merge requests could not be listed: "
        "GitLab at gitlab.example.com refused the token: it is wrong, revoked or has expired"
    )
    for _ in range(3):
        waiting(client)
        clock[0] += 60
    assert logged() == [refused]

    # Once the host has answered, the same reason is news again.
    gitlab.token = "a-token-that-has-expired"
    assert waiting(client)["errors"] == []
    clock[0] += 60
    gitlab.token = TOKEN
    waiting(client)
    clock[0] += 60
    assert logged() == [refused, refused]

    # And so is another reason.
    gitlab.token = "a-token-that-has-expired"
    gitlab.instead["merge_requests"] = httpx.Response(403, json={"message": "403 Forbidden"})
    waiting(client)
    assert len(logged()) == 3
    assert "did not let the token list the merge requests" in logged()[2]


def hooked(env, **fields):
    """A repository with a merge request token and a webhook."""
    _, credentials = env
    secret = credentials.create(CredentialCreate(name="hook", credential_type="token", fields={"token": HOOK_SECRET}))
    return repository(env, webhook_credential_id=secret.id, **fields)


MERGE_REQUEST_EVENT = {"object_kind": "merge_request", "object_attributes": {"iid": 1, "action": "open"}}


def test_a_merge_request_event_of_the_webhook_makes_the_host_be_asked_again_at_once(env, gitlab, monkeypatch, clock):
    repo = hooked(env)
    client = _client(env, monkeypatch)
    assert waiting(client)["items"] == []
    gitlab.opened("Add VLAN 30")

    response = hook(client, repo, body=MERGE_REQUEST_EVENT, headers={"x-gitlab-event": "Merge Request Hook"})

    assert (response.status_code, response.json()) == (200, {"status": "merge requests are asked for again"})
    assert [one["title"] for one in waiting(client)["items"]] == ["Add VLAN 30"]


def test_a_merge_request_event_with_the_wrong_secret_changes_nothing(env, gitlab, monkeypatch, clock):
    repo = hooked(env)
    client = _client(env, monkeypatch)
    waiting(client)
    gitlab.opened("Add VLAN 30")

    response = hook(
        client, repo, body=MERGE_REQUEST_EVENT, token="wrong", headers={"x-gitlab-event": "Merge Request Hook"}
    )

    assert response.status_code == 401
    assert waiting(client)["items"] == []


def test_a_merge_that_the_webhook_reports_as_a_push_takes_it_away_at_once(env, gitlab, monkeypatch, clock):
    repo = hooked(env)
    client = _client(env, monkeypatch)
    send(client, repo)
    assert len(waiting(client)["items"]) == 1
    gitlab.known[0]["state"] = "merged"

    assert hook(client, repo, body=PUSH).status_code == 202

    assert waiting(client)["items"] == []


def test_another_event_of_the_webhook_does_not_make_the_host_be_asked_again(env, gitlab, monkeypatch, clock):
    repo = hooked(env)
    client = _client(env, monkeypatch)
    waiting(client)

    note = hook(client, repo, body={"object_kind": "note"}, headers={"x-gitlab-event": "Note Hook"})
    elsewhere = hook(client, repo, body={**PUSH, "ref": "refs/heads/other"})

    assert (note.status_code, elsewhere.status_code) == (200, 200)
    waiting(client)
    assert len(asked(gitlab)) == 1


def test_a_repository_that_follows_another_branch_now_is_asked_about_that_one_at_once(env, gitlab, monkeypatch, clock):
    manager, _ = env
    gitlab.branches["stage"] = {"README.md": "# stage\n"}
    repo = repository(env)
    client = _client(env, monkeypatch)
    gitlab.opened("Into main", target="main")
    gitlab.opened("Into stage", target="stage")
    assert [one["title"] for one in waiting(client)["items"]] == ["Into main"]

    manager.update(repo.id, GitRepositoryUpdate(branch="stage"), updated_by="admin")

    (one,) = waiting(client)["items"]
    assert (one["title"], one["target_branch"]) == ("Into stage", "stage")


@pytest.mark.parametrize("changed", ["branch", "merge_request_credential_id", "url"])
def test_a_repository_that_another_api_process_has_changed_is_asked_about_again_at_once(
    env, gitlab, monkeypatch, clock, changed
):
    # Each API process remembers the answers by itself and reads the repositories from the database they share.
    manager, credentials = env
    gitlab.branches["stage"] = {"README.md": "# stage\n"}
    repo = repository(env)
    client = _client(env, monkeypatch)
    gitlab.opened("Into main", target="main")
    gitlab.opened("Into stage", target="stage")
    assert [one["title"] for one in waiting(client)["items"]] == ["Into main"]
    other = credentials.create(CredentialCreate(name="other", credential_type="token", fields={"token": "another"}))
    new = {
        "branch": "stage",
        "merge_request_credential_id": other.id,
        "url": "https://gitlab.example.com/net/another-project.git",
    }

    with manager._session() as session:
        row = session.get(GitRepositoryRow, repo.id)
        setattr(row, changed, new[changed])
        session.add(row)
        session.commit()

    listed = waiting(client)
    if changed == "branch":
        assert [(one["title"], one["target_branch"]) for one in listed["items"]] == [("Into stage", "stage")]
    else:
        # Asked with the other token, or about the other project: this host knows neither.
        assert (listed["items"], len(listed["errors"])) == ([], 1)


def test_a_host_gets_less_time_to_list_than_to_take_a_merge_request(env, gitlab, monkeypatch):
    # A page waits for the list, so a host that does not answer is given up on sooner.
    repo = repository(env)
    client = _client(env, monkeypatch)
    given = []

    class Timed(gitlab_api.GitLab):
        def __init__(self, *args, timeout, **kwargs):
            given.append(timeout)
            super().__init__(*args, timeout=timeout, **kwargs)

    monkeypatch.setattr("acex.git_sync.manager.GitLab", Timed)

    waiting(client)
    assert send(client, repo).status_code == 201

    assert given == [10, 30]


def test_a_repository_that_is_deleted_is_no_longer_asked(env, gitlab, monkeypatch, clock):
    manager, _ = env
    repo = repository(env)
    client = _client(env, monkeypatch)
    gitlab.opened("Add VLAN 30")
    assert len(waiting(client)["items"]) == 1

    manager.delete(repo.id)

    assert waiting(client) == {"items": [], "errors": [], "truncated": False}
    assert len(asked(gitlab)) == 1


def test_the_list_is_for_signed_in_users_and_is_not_taken_for_a_repository(env, gitlab, monkeypatch):
    client = _client(env, monkeypatch)

    assert client.get(WAITING).status_code == 401
    assert client.get(WAITING, headers=ANNA).json() == {"items": [], "errors": [], "truncated": False}


@pytest.mark.parametrize(
    ("headers", "body", "kind"),
    [
        ({"x-gitlab-event": "Merge Request Hook"}, {"object_kind": "merge_request"}, "merge_request"),
        ({}, {"object_kind": "merge_request"}, "merge_request"),
        ({"x-gitlab-event": "Merge Request Hook"}, {}, "merge_request"),
        # A pull request of GitHub is not listed, so its event is not acted on.
        ({"x-github-event": "pull_request"}, {"action": "opened"}, "other"),
        ({"x-gitlab-event": "Note Hook"}, {"object_kind": "note"}, "other"),
        ({"x-gitlab-event": "Push Hook"}, {"object_kind": "push", "ref": "refs/heads/main"}, "push"),
    ],
)
def test_a_merge_request_event_is_told_from_the_others(headers, body, kind):
    assert webhook.event_of(headers, json.dumps(body).encode()).kind == kind
