from __future__ import annotations

import importlib
import importlib.metadata
import logging
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

from acex_devkit.drivers import NetworkElementDriver
from acex_devkit.models.ned import Ned

from acex_client.exceptions import AcexNedIncompatibleError, AcexNedInstallError
from acex_client.resources.base import (
    ActionMixin,
    Resource,
    action,
)

logger = logging.getLogger("acex_client.neds")

_ENTRY_POINT_GROUP = "acex.neds"


def _top_level_modules(package_name: str) -> set[str]:
    """Return the top-level import names provided by an installed distribution."""
    try:
        dist = importlib.metadata.distribution(package_name)
    except importlib.metadata.PackageNotFoundError:
        return set()

    top_level = dist.read_text("top_level.txt")
    if top_level:
        return {line.strip() for line in top_level.splitlines() if line.strip()}
    return {f.parts[0] for f in (dist.files or []) if len(f.parts) > 1 and f.suffix == ".py"}


def _local_drivers() -> dict[str, dict]:
    """Return locally installed NEDs keyed by NED id, the entry point's name -> {package_name, version, entry_point}."""
    result: dict[str, dict] = {}
    for ep in importlib.metadata.entry_points(group=_ENTRY_POINT_GROUP):
        result[ep.name] = {
            "package_name": ep.dist.name,
            "version": ep.dist.version,
            "entry_point": ep,
        }
    return result


def _declared_interface(driver_class) -> int | None:
    """The NED interface a driver class declares, or None when it does not say it as a plain number."""
    value = getattr(driver_class, "interface_version", None)
    return value if type(value) is int else None


def _interface_problem(name: str, version: str, interface: int | None, runs: frozenset[int] | None) -> str | None:
    """Why a driver that declares `interface` cannot run in a process that runs `runs`, or None when it can.

    A driver that does not declare an interface is not held against: that is what every driver looks like
    when the backend that serves it predates the number. Nor is any driver, when the process names none.
    """
    if runs is None or interface is None or interface in runs:
        return None
    runs_text = ", ".join(str(number) for number in sorted(runs))
    if interface > max(runs):
        remedy = "update this agent or worker"
    elif interface < min(runs):
        remedy = "update the API, whose driver is older"
    else:
        remedy = "update this agent or worker, or the API"
    return f"{name} v{version} implements NED interface {interface}, this process runs {runs_text}: {remedy}"


def _interfaces(ned_interfaces: Iterable[int] | None) -> frozenset[int] | None:
    if ned_interfaces is None:
        return None
    try:
        interfaces = frozenset(ned_interfaces)
    except TypeError:
        raise TypeError(f"ned_interfaces must be a collection of numbers such as [2], not {ned_interfaces!r}") from None
    if isinstance(ned_interfaces, str | bytes) or not all(type(number) is int for number in interfaces):
        raise TypeError(f"ned_interfaces must be a collection of numbers such as [2], not {ned_interfaces!r}")
    if not interfaces:
        raise ValueError("ned_interfaces names no interface: name the ones the process can run, or leave it out")
    return interfaces


class Neds(Resource, ActionMixin):
    """NED (Network Element Driver) metadata and downloads — `/neds/*`.

    Also exposes local-driver operations (`get_missing`, `install`,
    `get_driver_instance`) used by the collection agent to sync and load drivers.

    With `ned_interfaces`, the NED interfaces the process can run, a driver that
    declares another one is not installed or handed out, and `incompatible` says why.
    A driver that does not declare one is not held against.
    """

    path = "/neds"
    response_model = Ned  # type: ignore
    list_model = Ned  # type: ignore
    create_model = None  # type: ignore
    update_model = None  # type: ignore

    def __init__(self, rest, ned_interfaces: Iterable[int] | None = None):
        super().__init__(rest)
        self._loaded: dict[str, NetworkElementDriver] = {}
        self.ned_interfaces = _interfaces(ned_interfaces)
        # Why a NED the API publishes is not used, and why the copy installed here is not: they come from
        # different places and are forgotten at different times.
        self._published_problems: dict[str, str] = {}
        self._installed_problems: dict[str, str] = {}
        self._warned: set[str] = set()

    @property
    def incompatible(self) -> dict[str, str]:
        """The NEDs this process does not use, by name, and why. What is wrong with the installed copy
        comes before what is wrong with the version the API publishes."""
        return {**self._published_problems, **self._installed_problems}

    def refusal(self, ned: Ned) -> str | None:
        """Why this process cannot run the NED the API publishes, or None when it can."""
        return _interface_problem(ned.name, ned.version, getattr(ned, "interface_version", None), self.ned_interfaces)

    def _note(self, problems: dict[str, str], ned_id: str, problem: str, exc_info: BaseException | None = None) -> None:
        problems[ned_id] = problem
        if problem not in self._warned:
            self._warned.add(problem)
            logger.warning("NED not used: %s", problem, exc_info=exc_info)

    def _forget(self, problems: dict[str, str], ned_id: str) -> None:
        problem = problems.pop(ned_id, None)
        if problem is not None:
            self._warned.discard(problem)

    @action("GET", "")
    def query(self) -> list[Ned]: ...

    @action("GET", "{ned_id}")
    def get(self, ned_id: str) -> Ned: ...

    def download(self, filename: str) -> bytes:
        """Download a NED wheel as raw bytes."""
        return self.rest.download(f"{self.path}/download/{filename}")

    def get_missing(self) -> list[Ned]:
        """Return NEDs available on the backend but not installed locally
        (or installed at a different version).

        A NED this process cannot run is left out and noted in `incompatible`.
        """
        remote = self.query()
        local = _local_drivers()
        listed = {ned.name for ned in remote}
        for name in [name for name in self._published_problems if name not in listed]:
            self._forget(self._published_problems, name)
        missing: list[Ned] = []
        for ned in remote:
            problem = self.refusal(ned)
            if problem is not None:
                self._note(self._published_problems, ned.name, problem)
                continue
            self._forget(self._published_problems, ned.name)
            installed = local.get(ned.name)
            if installed is None or installed["version"] != ned.version:
                missing.append(ned)
        return missing

    def installed_version(self, ned_id: str) -> str | None:
        """Return the locally installed version of a NED, or None if it is not installed."""
        installed = _local_drivers().get(ned_id)
        return installed["version"] if installed else None

    def install(self, ned: Ned) -> bool:
        """Download a NED wheel from the backend and pip-install it into the
        current environment.

        Returns True when the driver is usable in this process straight away,
        and False when the package was already imported at an older version —
        pip replaces the files on disk, but the interpreter keeps serving the
        module it already loaded, so that case needs an agent restart.

        Raises AcexNedInstallError if pip fails or the installed distribution
        does not show up afterwards, and AcexNedIncompatibleError, before anything
        is downloaded, if the NED declares an interface this process cannot run.
        """
        problem = self.refusal(ned)
        if problem is not None:
            self._note(self._published_problems, ned.name, problem)
            raise AcexNedIncompatibleError(problem)

        if not ned.filename:
            raise AcexNedInstallError(
                f"The backend has no wheel of NED {ned.name}: it is installed there from source, or could not be loaded"
            )
        wheel_bytes = self.download(filename=ned.filename)

        # Installing an upgrade over an already-imported package cannot take
        # effect in this process, so find that out before pip moves the files.
        stale_modules = _top_level_modules(ned.package_name) & sys.modules.keys()

        with tempfile.TemporaryDirectory(prefix="acex-ned-") as tmpdir:
            wheel = Path(tmpdir) / ned.filename
            wheel.write_bytes(wheel_bytes)
            # --upgrade (rather than --force-reinstall) installs exactly this
            # wheel, including downgrades, but leaves satisfied dependencies
            # alone instead of re-resolving the whole tree against PyPI.
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--upgrade",
                    "--no-input",
                    "--disable-pip-version-check",
                    "--no-warn-script-location",
                    str(wheel),
                ],
                capture_output=True,
                text=True,
            )

        if result.returncode != 0:
            output = (result.stderr or result.stdout or "").strip().splitlines()
            raise AcexNedInstallError(
                f"pip install of {ned.filename} failed (exit {result.returncode}): " + " | ".join(output[-5:])
            )

        pip_summary = (result.stdout or "").strip().splitlines()
        logger.debug("pip install %s: %s", ned.filename, pip_summary[-1] if pip_summary else "no output")

        # pip wrote into site-packages behind the interpreter's back; drop the
        # cached directory listings so the new distribution is discoverable.
        importlib.invalidate_caches()

        installed = _local_drivers().get(ned.name)
        if installed is None:
            raise AcexNedInstallError(
                f"{ned.package_name} {ned.version} installed, but no '{_ENTRY_POINT_GROUP}' "
                f"entry point named '{ned.name}' was found afterwards"
            )
        if installed["version"] != ned.version:
            raise AcexNedInstallError(
                f"{ned.package_name} reports version {installed['version']} after installing {ned.version}"
            )

        return not stale_modules

    def load(self, ned_id: str | None) -> NetworkElementDriver:
        """Return a driver for ned_id at the version the backend serves, installing or
        upgrading it from the backend first if needed.

        The version is checked against the backend on every call. Drivers are stateless,
        so one instance per ned_id is cached for the process. Raises AcexNedInstallError
        if ned_id is empty, the install fails, or a newer version can only take effect
        after a restart, and AcexNedIncompatibleError (an AcexNedInstallError) if this
        process cannot run the driver, whether the backend publishes it as another NED
        interface or the installed copy declares one, or cannot be loaded.
        """
        if not ned_id:
            raise AcexNedInstallError("No NED assigned")

        ned = self.get(ned_id=ned_id)
        problem = self.refusal(ned)
        if problem is not None:
            self._note(self._published_problems, ned_id, problem)
            raise AcexNedIncompatibleError(problem)
        self._forget(self._published_problems, ned_id)
        if self.installed_version(ned_id) != ned.version and not self.install(ned):
            raise AcexNedInstallError(f"{ned_id} upgraded to {ned.version}, restart the process to load it")

        if ned_id not in self._loaded:
            driver = self.get_driver_instance(ned_id)
            if driver is None:
                raise AcexNedIncompatibleError(
                    self.incompatible.get(ned_id) or f"{ned_id} v{ned.version} is installed but cannot be used"
                )
            self._loaded[ned_id] = driver
        return self._loaded[ned_id]

    def get_driver_instance(self, ned_id: str):
        """Return an instantiated NED driver by its NED id: the name of its `acex.neds` entry point.

        Looks up locally installed NEDs via the `acex.neds` entry-point group.
        Returns None if the driver is not installed, or if it is installed but this
        process cannot use it: it declares an interface the process cannot run, or it
        cannot be loaded (see `incompatible`).
        """
        for ep in importlib.metadata.entry_points(group=_ENTRY_POINT_GROUP):
            if ep.name != ned_id:
                continue
            version = ep.dist.version
            try:
                driver_class = ep.load()
            except Exception as error:
                return self._not_loadable(ned_id, version, error)
            problem = _interface_problem(ned_id, version, _declared_interface(driver_class), self.ned_interfaces)
            if problem is not None:
                self._note(self._installed_problems, ned_id, problem)
                return None
            try:
                driver = driver_class()
            except Exception as error:
                return self._not_loadable(ned_id, version, error)
            self._forget(self._installed_problems, ned_id)
            return driver
        return None

    def _not_loadable(self, ned_id: str, version: str, error: Exception) -> None:
        self._note(
            self._installed_problems,
            ned_id,
            f"{ned_id} v{version} could not be loaded: {type(error).__name__}: {error}",
            exc_info=error,
        )
