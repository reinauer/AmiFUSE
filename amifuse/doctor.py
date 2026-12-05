"""
Diagnostic checks for amifuse environment readiness.

Provides structured check results with optional --fix mode and JSON output.
"""

import contextlib
import dataclasses
from importlib import metadata as importlib_metadata
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional


@dataclasses.dataclass
class CheckResult:
    name: str
    status: str  # "ok", "warning", "error"
    message: str
    fixable: bool = False
    fix_fn: Optional[Callable] = None
    fix_description: Optional[str] = None


def _amitools_requirement() -> str:
    """The amitools requirement installed AmiFUSE declares, pin included.

    Read from the package metadata, so the hint follows pyproject.toml's
    pin without a copy of it here.
    """
    try:
        for req in importlib_metadata.requires("amifuse") or ():
            if req.startswith("amitools") and ";" not in req:
                return req.replace(" ", "")
    except importlib_metadata.PackageNotFoundError:
        pass
    return "amitools[vamos]"


def run_checks() -> List[CheckResult]:
    """Run all diagnostic checks and return results."""
    results = []

    # 1. Python version
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 11):
        results.append(CheckResult("python", "ok", f"Python {py_ver}"))
    else:
        results.append(CheckResult("python", "error", f"Python {py_ver} (requires 3.11+)"))

    # 2. amitools
    try:
        import amitools  # type: ignore
        ver = getattr(amitools, "__version__", None)
        msg = f"amitools {ver}" if ver else "amitools is installed"
        results.append(CheckResult("amitools", "ok", msg))
    except ImportError:
        results.append(CheckResult(
            "amitools", "error", "amitools is not installed",
            fixable=True, fix_description=f'pip install "{_amitools_requirement()}"',
        ))

    # 3. machine68k (subprocess isolation -- segfaults can kill the process)
    try:
        proc = subprocess.run(
            [sys.executable, "-c",
             "import machine68k; m = machine68k.Machine(0, 1024); del m"],
            capture_output=True, timeout=10,
        )
        rc = proc.returncode
        if rc == 0:
            results.append(CheckResult("machine68k", "ok", "machine68k is working"))
        elif rc in (-1073741819, -11):
            # Segfault on Windows (-1073741819 = 0xC0000005) or Unix (-11 = SIGSEGV)
            results.append(CheckResult(
                "machine68k", "warning",
                "machine68k segfaults -- reinstall machine68k 0.5.2 or newer",
                fixable=True, fix_description=(
                    "Re-run tools/install-windows.ps1 to reinstall the upstream wheel"
                    if sys.platform == "win32"
                    else "pip install --upgrade 'machine68k>=0.5.2'"
                ),
            ))
        else:
            # rc == 1 or other non-zero: likely ImportError
            results.append(CheckResult(
                "machine68k", "error", "machine68k is not installed",
                fixable=True, fix_description=(
                    "Re-run tools/install-windows.ps1 to install the upstream wheel"
                    if sys.platform == "win32"
                    else "pip install 'machine68k>=0.5.2'"
                ),
            ))
    except subprocess.TimeoutExpired:
        results.append(CheckResult("machine68k", "warning", "machine68k check timed out"))
    except OSError:
        results.append(CheckResult("machine68k", "error", "Could not run machine68k check"))

    # 4. fusepy. Query package metadata without loading libfuse.
    try:
        ver = importlib_metadata.version("fusepy")
        results.append(CheckResult("fusepy", "ok", f"fusepy {ver}"))
    except importlib_metadata.PackageNotFoundError:
        results.append(CheckResult(
            "fusepy", "error", "fusepy is not installed",
            fixable=True, fix_description="pip install fusepy",
        ))

    # 5. FUSE backend
    from . import platform as plat
    backend = plat.detect_fuse_backend()
    if backend["installed"]:
        ver_str = f" {backend['version']}" if backend.get("version") else ""
        results.append(CheckResult(
            "fuse_backend", "ok", f"{backend['name']}{ver_str} is installed",
        ))
    else:
        if sys.platform.startswith("win"):
            fix_desc = "Install WinFSP from https://winfsp.dev or: winget install WinFsp.WinFsp"
        elif sys.platform.startswith("darwin"):
            fix_desc = "Install macFUSE: brew install --cask macfuse"
        else:
            fix_desc = "Install FUSE: sudo apt install fuse3 libfuse-dev (or equivalent)"
        results.append(CheckResult(
            "fuse_backend", "error", f"{backend['name']} is not installed",
            fixable=False, fix_description=fix_desc,
        ))

    # 6. The FastFileSystem that FFS/OFS volumes without their own driver use
    results.append(_drivers_check())

    # 7-8b. Windows shell integration: registration status plus, when
    # registered, tray dependencies and wscript availability. One import
    # and one registry probe shared by all three checks; skipped entirely
    # when windows_shell cannot be imported.
    if sys.platform.startswith("win"):
        try:
            from .windows_shell import is_registered, register
            shell_registered = is_registered()
        except ImportError:
            # windows_shell (or winreg inside it) not available -- skip all
            # three shell checks, like the per-check guards used to.
            shell_registered = None
        if shell_registered is not None:

            # 7. Shell registration
            if shell_registered:
                results.append(CheckResult(
                    "shell_registration", "ok", "File associations are registered",
                ))
            else:
                results.append(CheckResult(
                    "shell_registration", "warning",
                    "File associations are not registered",
                    fixable=True, fix_fn=register,
                    fix_description="Run: amifuse register",
                ))

            if shell_registered:
                # 8. Tray dependencies
                import importlib.util
                missing = []
                if importlib.util.find_spec("pystray") is None:
                    missing.append("pystray")
                if importlib.util.find_spec("PIL") is None:
                    missing.append("Pillow")
                if missing:
                    pkgs = " ".join(missing)
                    results.append(CheckResult(
                        "tray_deps", "warning",
                        f"Tray dependencies missing: {pkgs}",
                        fixable=True,
                        fix_fn=lambda _pkgs=pkgs: __import__("subprocess").check_call(
                            [sys.executable, "-m", "pip", "install"] + _pkgs.split()),
                        fix_description=f"Run: pip install {pkgs}",
                    ))
                else:
                    results.append(CheckResult(
                        "tray_deps", "ok",
                        "Tray dependencies installed (pystray, Pillow)",
                    ))

                # 8b. WScript availability (needed for context menu actions)
                if not shutil.which("wscript.exe"):
                    results.append(CheckResult(
                        "wscript", "warning",
                        "wscript.exe not found on PATH; context menu actions will not work",
                    ))
                else:
                    results.append(CheckResult(
                        "wscript", "ok",
                        "wscript.exe available for context menu actions",
                    ))

    # 9. PATH check
    if shutil.which("amifuse"):
        results.append(CheckResult("path", "ok", "amifuse is on PATH"))
    else:
        # Use the Python executable's directory directly (not Scripts subdir)
        scripts_dir = str(Path(sys.executable).parent)
        if sys.platform.startswith("win"):
            def _fix_path_windows():
                import winreg
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, r"Environment", 0,
                    winreg.KEY_READ | winreg.KEY_WRITE,
                ) as key:
                    try:
                        current, _ = winreg.QueryValueEx(key, "Path")
                    except FileNotFoundError:
                        current = ""
                    if scripts_dir.lower() not in current.lower():
                        new_path = f"{current};{scripts_dir}" if current else scripts_dir
                        winreg.SetValueEx(key, "Path", 0, winreg.REG_EXPAND_SZ, new_path)
                        print(f"Added {scripts_dir} to user PATH (restart terminal to take effect)")

            results.append(CheckResult(
                "path", "warning", f"amifuse not found on PATH (expected in {scripts_dir})",
                fixable=True, fix_fn=_fix_path_windows,
                fix_description=f"Add {scripts_dir} to user PATH",
            ))
        else:
            # Unix: prefer zshrc on macOS, bashrc on Linux
            shell_rc = None
            if sys.platform.startswith("darwin"):
                for rc in (Path.home() / ".zshrc", Path.home() / ".bashrc"):
                    if rc.exists():
                        shell_rc = rc
                        break
                if shell_rc is None:
                    shell_rc = Path.home() / ".zshrc"
            else:
                for rc in (Path.home() / ".bashrc", Path.home() / ".zshrc"):
                    if rc.exists():
                        shell_rc = rc
                        break
                if shell_rc is None:
                    shell_rc = Path.home() / ".bashrc"

            def _fix_path_unix(rc_file=shell_rc, path_dir=scripts_dir):
                line = f'\nexport PATH="$PATH:{path_dir}"\n'
                with open(rc_file, "a") as f:
                    f.write(line)
                print(f"Appended PATH export to {rc_file} (restart terminal to take effect)")

            results.append(CheckResult(
                "path", "warning", f"amifuse not found on PATH (expected in {scripts_dir})",
                fixable=True, fix_fn=_fix_path_unix,
                fix_description=f"Add {scripts_dir} to {shell_rc}",
            ))

    return results


def _drivers_check() -> CheckResult:
    """Check the bundled FastFileSystem and the user's copy, and name the
    handler DOS0-DOS7 volumes would use, grouped by handler."""
    from . import driver_resolver as dr

    user_dir = dr.user_driver_dir() or dr.NO_USER_DRIVER_DIR
    serving: Dict[Optional[str], List[str]] = {}
    for dos_type in range(dr.DOS_BASE, dr.DOS_BASE + 8):
        try:
            description = dr.find_folder_driver(dos_type, "", quiet=True).description
        except dr.DriverNotFound:
            description = None
        serving.setdefault(description, []).append(dr.dos_tag(dos_type))

    parts = [p for p in (dr.bundled_problem(), dr.user_copy_problem()) if p]
    status = "warning" if parts else "ok"
    for description, tags in serving.items():
        served_by = description or f"none; place your own FastFileSystem in {user_dir}"
        parts.append(f"{dr.dos_range(tags)}: {served_by}")
    fix = None
    if status == "warning":
        fix = f"Reinstall AmiFUSE, or place a readable FastFileSystem in {user_dir}"
    return CheckResult("drivers", status, "; ".join(parts), fix_description=fix)


def _overall_status(checks: List[CheckResult]) -> str:
    statuses = [c.status for c in checks]
    if "error" in statuses:
        return "not_ready"
    if "warning" in statuses:
        return "degraded"
    return "ready"


def _apply_fixes(checks: List[CheckResult], verbose: bool) -> None:
    """Run fix functions for all fixable non-ok checks.

    With verbose=False (JSON mode) the per-fix progress lines are suppressed
    and anything the fix functions print is redirected to stderr, so stdout
    stays valid JSON.
    """
    if sys.platform.startswith("win"):
        symbols = {"ok": "+", "warning": "!", "error": "X", "fix": "*"}
    else:
        symbols = {"ok": "✔", "warning": "⚠", "error": "✘", "fix": "\U0001f527"}

    for check in checks:
        if check.status == "ok":
            continue
        if check.fixable and check.fix_fn:
            if verbose:
                print(f"  [{symbols['fix']}] {check.name}: {check.fix_description}")
            try:
                if verbose:
                    check.fix_fn()
                else:
                    with contextlib.redirect_stdout(sys.stderr):
                        check.fix_fn()
            except Exception as e:
                print(f"      Failed: {e}", file=sys.stdout if verbose else sys.stderr)
        elif check.fix_description and verbose:
            print(f"  [{symbols[check.status]}] {check.name}: {check.fix_description}")


def cmd_doctor(args) -> None:
    """Main entry point for the doctor subcommand."""
    from . import __version__

    use_json = getattr(args, "json", False)
    fix_mode = getattr(args, "fix", False)

    checks = run_checks()

    if fix_mode:
        if not use_json:
            print(f"amifuse {__version__} -- fixing issues\n")
        _apply_fixes(checks, verbose=not use_json)
        if not use_json:
            print("\nRe-checking...\n")
        # Re-run so the report reflects the post-fix state
        checks = run_checks()

    overall = _overall_status(checks)

    if use_json:
        output = {
            "overall_status": overall,
            "platform": sys.platform,
            "version": __version__,
            "checks": [
                {
                    "name": c.name,
                    "status": c.status,
                    "message": c.message,
                    "fixable": c.fixable,
                    "fix_description": c.fix_description,
                }
                for c in checks
            ],
        }
        print(json.dumps(output, indent=2))
    else:
        _print_human(checks, overall, __version__)

    if fix_mode:
        return  # fix mode always exits 0
    sys.exit({"ready": 0, "not_ready": 1, "degraded": 2}[overall])


def _print_human(checks: List[CheckResult], overall: str, version: str) -> None:
    """Print human-readable check results."""
    if sys.platform.startswith("win"):
        symbols = {"ok": "+", "warning": "!", "error": "X"}
    else:
        symbols = {"ok": "✔", "warning": "⚠", "error": "✘"}

    print(f"amifuse {version} environment check\n")
    for check in checks:
        sym = symbols[check.status]
        print(f"  [{sym}] {check.name}: {check.message}")
    print(f"\nOverall: {overall}")
