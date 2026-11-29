"""Integration test conftest -- machine68k probe + fixture providers."""
from __future__ import annotations

import os
import shutil
import string
import subprocess
import sys
import time

import pytest

from tests.fixtures.paths import FIXTURE_ROOT, PFS3AIO, PFS3_HDF


_MOUNT_POLL_INTERVAL = 0.5   # seconds between ismount checks
_MOUNT_TIMEOUT = 15.0        # max seconds to wait for mount
_UNMOUNT_TIMEOUT = 10.0      # max seconds to wait for unmount subprocess
_PROCESS_KILL_TIMEOUT = 5.0  # max seconds to wait after kill


def _machine68k_works() -> bool:
    """Subprocess probe -- safe against segfaults from C extension."""
    try:
        result = subprocess.run(
            [sys.executable, "-c", "import machine68k; machine68k.CPU(1)"],
            capture_output=True, timeout=10,
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def _fuse_problem() -> str | None:
    """Return why FUSE mounts can't run here, or None if they can.

    - Import `fuse` (fusepy). fusepy raises EnvironmentError at import time
      when libfuse/WinFSP is not installed. ImportError means fusepy itself
      is missing.
    - On Linux only: secondary check for fusermount/fusermount3 binary
      (needed for unmount, not strictly for mount, but indicates fuse3 is
      properly installed).

    Does NOT use platform.check_fuse_available() -- that function only
    checks WinFSP on Windows and is a no-op on macOS/Linux.
    """
    # Primary check: can fusepy find a FUSE library?
    try:
        from fuse import FUSE  # noqa: F401
    except EnvironmentError as exc:
        # libfuse/WinFSP not installed
        return f"FUSE backend not available: {exc}"
    except ImportError:
        # fusepy itself not installed
        return "fusepy not installed (pip install fusepy)"

    # Secondary check on Linux: verify fusermount binary exists
    if sys.platform.startswith("linux"):
        if not (shutil.which("fusermount") or shutil.which("fusermount3")):
            return "Neither fusermount nor fusermount3 found on PATH"

    return None


def _exit_if_required_backend_is_missing():
    """Stop the run when CI requires a backend that doesn't work here.

    Without these variables a missing backend skips the tests that need it,
    and pytest exits 0. CI sets them so that a green job means its tests ran.
    They cover every skip for the same reason, including the probes in
    the test modules that aren't integration-marked, by ending the run here.
    """
    if os.environ.get("AMIFUSE_REQUIRE_M68K") and not _machine68k_works():
        pytest.exit("AMIFUSE_REQUIRE_M68K is set, but the machine68k CPU "
                    "does not work", returncode=1)
    if os.environ.get("AMIFUSE_REQUIRE_FUSE"):
        problem = _fuse_problem()
        if problem is not None:
            pytest.exit(f"AMIFUSE_REQUIRE_FUSE is set: {problem}", returncode=1)


_m68k_checked = False
_m68k_available = False


def pytest_collection_modifyitems(config, items):
    """Skip integration tests when machine68k or fixtures are unavailable.

    Skip hierarchy: no fixtures -> skip integration tests that aren't
    marked no_fixtures, then no machine68k -> skip all integration.
    Tests that don't need either (help, doctor) should use tests/unit/
    instead.
    """
    global _m68k_checked, _m68k_available

    _exit_if_required_backend_is_missing()

    has_integration = any(
        item.get_closest_marker("integration") is not None for item in items
    )
    if not has_integration:
        return

    if FIXTURE_ROOT is None:
        skip = pytest.mark.skip(
            reason="No fixture root found (set AMIFUSE_FIXTURE_ROOT or place fixtures in ~/AmigaOS/AmiFuse)"
        )
        for item in items:
            if (item.get_closest_marker("integration") is not None
                    and item.get_closest_marker("no_fixtures") is None):
                item.add_marker(skip)

    if not _m68k_checked:
        _m68k_available = _machine68k_works()
        _m68k_checked = True

    if not _m68k_available:
        skip = pytest.mark.skip(reason="machine68k CPU not functional")
        for item in items:
            if item.get_closest_marker("integration") is not None:
                item.add_marker(skip)


@pytest.fixture(scope="session")
def fixture_root():
    if FIXTURE_ROOT is None:
        pytest.skip("No fixture root found")
    return FIXTURE_ROOT


@pytest.fixture(scope="session")
def pfs3_driver():
    if PFS3AIO is None or not PFS3AIO.exists():
        pytest.skip("PFS3 handler not found")
    return PFS3AIO


@pytest.fixture(scope="session")
def pfs3_image():
    if PFS3_HDF is None or not PFS3_HDF.exists():
        pytest.skip("PFS3 test image not found")
    return PFS3_HDF


@pytest.fixture(scope="session")
def fuse_available():
    """Detect FUSE backend availability; skip all fuse-marked tests if absent.

    Returns the platform name string ('darwin', 'linux', 'win32').
    """
    problem = _fuse_problem()
    if problem is not None:
        pytest.skip(problem)

    return sys.platform


# Mount logs of a test (mount_image(log=True)), shown when it fails.
_MOUNT_LOGS = pytest.StashKey[list]()
# Lines of a mount log a failure report shows, from its end.
_MOUNT_LOG_LINES = 400


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Add the mount logs of a failed test to its report."""
    outcome = yield
    report = outcome.get_result()
    if not report.failed:
        return
    for log in item.stash.get(_MOUNT_LOGS, []):
        try:
            lines = log.read_text(errors="replace").splitlines()
        except OSError as exc:
            lines = [f"(unreadable: {exc})"]
        shown = lines[-_MOUNT_LOG_LINES:]
        cut = len(lines) - len(shown)
        head = [f"({cut} earlier lines in {log})"] if cut else []
        report.sections.append(
            (f"mount log {log.name} ({report.when})", "\n".join(head + shown)))


def _read_log(log) -> str:
    try:
        return log.read_text(errors="replace")
    except OSError as exc:
        return f"(unreadable: {exc})"


@pytest.fixture
def mount_image(fuse_available, tmp_path, request):
    """Factory fixture: mount an Amiga image and yield (process, mountpoint).

    Usage in test:
        def test_something(mount_image, pfs3_image, pfs3_driver):
            proc, mp = mount_image(pfs3_image, driver=pfs3_driver)
            assert os.path.ismount(mp)

    The factory handles:
    - Mountpoint creation (tmpdir on Unix, drive letter on Windows)
    - Launching `amifuse mount --interactive <image> --mountpoint <mp>`
      via subprocess.Popen (--interactive is the flag name; --foreground
      is an alias; both set dest="foreground" to True)
    - Polling os.path.ismount() until True or timeout, with os.listdir()
      as a secondary readiness check
    - Teardown: unmount, kill process, clean up mountpoint

    Parameters accepted by the returned callable:
        image: Path       -- path to disk image
        driver: Path      -- path to filesystem handler binary (optional)
        extra_args: list   -- additional CLI args (optional)
        timeout: float    -- mount detection timeout (default 15s)
        log: bool          -- write the mount's stdout and stderr to a file in
                              tmp_path instead of pipes, and show it in the
                              report if the test fails; proc.stdout and
                              proc.stderr are then None. Use it with
                              --debug, whose output would fill a pipe.
    """
    # Track all mounts created by this fixture instance for teardown
    _active_mounts = []

    def _find_available_drive_letter():
        """Find first available drive letter (D: through Z:) on Windows."""
        import ctypes
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        for i, letter in enumerate(string.ascii_uppercase):
            if letter < 'D':
                continue
            if not (bitmask & (1 << i)):
                return f"{letter}:"
        raise RuntimeError("No available drive letters found (D: through Z:)")

    def _mount(image, driver=None, extra_args=None, timeout=_MOUNT_TIMEOUT,
               mountmgr=False, log=False):
        # Build mountpoint
        if sys.platform.startswith("win"):
            # Windows: use drive-letter mounts for reliable os.path.ismount()
            # os.path.ismount() returns False for directory-based FUSE mounts
            # on Windows, so we use drive letters instead
            mountpoint_str = _find_available_drive_letter()
            mountpoint = mountpoint_str + "\\"
        else:
            # Unix: use tmp_path subdirectory
            mountpoint = tmp_path / f"mnt_{len(_active_mounts)}"
            mountpoint.mkdir(exist_ok=True)
            mountpoint_str = str(mountpoint)

        # Build command -- pass drive letter without trailing backslash on Windows
        mp_arg = mountpoint_str if sys.platform.startswith("win") else str(mountpoint)
        if mountmgr:
            assert sys.platform.startswith("win")
            mp_arg = "\\\\.\\" + mountpoint_str
        cmd = [
            sys.executable, "-m", "amifuse", "mount",
            str(image),
            "--interactive",  # prevents daemonization; alias for --foreground
            "--mountpoint", mp_arg,
        ]
        if driver is not None:
            cmd.extend(["--driver", str(driver)])
        if extra_args:
            cmd.extend(extra_args)

        # Launch mount process
        log_path = None
        if log:
            logs = request.node.stash.setdefault(_MOUNT_LOGS, [])
            log_path = tmp_path / f"mount-{len(logs)}.log"
            logs.append(log_path)
            out = open(log_path, "wb")
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=out if log else subprocess.PIPE,
                stderr=subprocess.STDOUT if log else subprocess.PIPE,
                # A failing test reads the log while the mount runs.
                env=dict(os.environ, PYTHONUNBUFFERED="1") if log else None,
                # On Windows, CREATE_NEW_PROCESS_GROUP allows clean termination
                creationflags=(
                    subprocess.CREATE_NEW_PROCESS_GROUP
                    if sys.platform.startswith("win") else 0
                ),
            )
        finally:
            if log:
                out.close()  # the child has its own handle

        def output() -> str:
            if log_path is not None:
                return f"output: {_read_log(log_path)}"
            stdout = proc.stdout.read().decode(errors="replace")
            stderr = proc.stderr.read().decode(errors="replace")
            return f"stdout: {stdout}\nstderr: {stderr}"

        # Cache parent device ID for Unix mount detection (st_dev changes
        # when FUSE attaches).
        if not sys.platform.startswith("win"):
            parent_dev = os.stat(os.path.dirname(str(mountpoint))).st_dev

        # Poll until mount is detected or timeout
        deadline = time.monotonic() + timeout
        mounted = False
        while time.monotonic() < deadline:
            # Check if process died early (bad image, missing driver, etc.)
            if proc.poll() is not None:
                raise RuntimeError(
                    f"Mount process exited early (rc={proc.returncode}).\n"
                    f"{output()}"
                )
            # Platform-aware readiness detection:
            # - Windows: drive letter doesn't exist until WinFSP creates it,
            #   so listdir not throwing means the mount appeared.
            # - Unix: mountpoint directory already exists, so listdir would
            #   succeed immediately. Instead check st_dev -- FUSE attaches a
            #   new device, so st_dev will differ from the parent directory.
            try:
                if sys.platform.startswith("win"):
                    os.listdir(str(mountpoint))
                else:
                    if os.stat(str(mountpoint)).st_dev != parent_dev:
                        mounted = True
                        break
                    else:
                        time.sleep(_MOUNT_POLL_INTERVAL)
                        continue
                mounted = True
                break
            except OSError:
                pass
            time.sleep(_MOUNT_POLL_INTERVAL)

        if not mounted:
            # Clean up the failed mount attempt and capture diagnostics
            proc.kill()
            proc.wait(timeout=_PROCESS_KILL_TIMEOUT)
            raise RuntimeError(
                f"Mount not detected at {mountpoint} within {timeout}s.\n"
                f"{output()}"
            )

        _active_mounts.append((proc, mountpoint))
        return proc, mountpoint

    yield _mount

    # === TEARDOWN ===
    # Unmount and kill all mounts created during this test, in reverse order
    for proc, mountpoint in reversed(_active_mounts):
        _teardown_mount(proc, mountpoint)


def _teardown_mount(proc, mountpoint):
    """Unmount and clean up a single mount. Best-effort, never raises."""
    mp_str = str(mountpoint)

    # Step 1: Try `amifuse unmount` (works on all platforms --
    # on Windows it internally does process termination)
    try:
        subprocess.run(
            [sys.executable, "-m", "amifuse", "unmount", mp_str],
            capture_output=True, text=True,
            timeout=_UNMOUNT_TIMEOUT, check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        pass

    # Step 2: If process is still alive, escalate
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=_PROCESS_KILL_TIMEOUT)
        except (subprocess.TimeoutExpired, OSError):
            pass

    if proc.poll() is None:
        try:
            proc.kill()
            proc.wait(timeout=_PROCESS_KILL_TIMEOUT)
        except (subprocess.TimeoutExpired, OSError):
            pass

    # Step 3: Drain stdout/stderr to avoid ResourceWarning
    for pipe in (proc.stdout, proc.stderr):
        try:
            if pipe is not None:
                pipe.close()
        except OSError:
            pass

    # Step 4: Clean up mountpoint directory
    # Drive-letter mounts on Windows don't need directory cleanup
    # On Unix, a stale FUSE mount may make the dir inaccessible -- ignore errors
    try:
        if os.path.isdir(mp_str) and not os.path.ismount(mp_str):
            os.rmdir(mp_str)
    except OSError:
        pass


@pytest.fixture
def pfs3_mount(mount_image, pfs3_image, pfs3_driver):
    """Mount the PFS3 test image and yield (process, mountpoint).

    Composes mount_image with the PFS3 fixtures from conftest.
    The pfs3_image and pfs3_driver fixtures already handle skipping
    when fixture files are missing.
    """
    proc, mountpoint = mount_image(pfs3_image, driver=pfs3_driver)
    return proc, mountpoint
