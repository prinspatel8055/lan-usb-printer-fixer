"""Windows privilege, PowerShell execution, and system command helpers."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Any


@dataclass
class CommandResult:
    """Result from executing a system or PowerShell command."""

    ok: bool
    returncode: int
    stdout: str
    stderr: str

    @property
    def output(self) -> str:
        return self.stdout.strip() or self.stderr.strip()


def is_admin() -> bool:
    """Return True if the current process has Windows Administrator privileges."""
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin(script_path: str | None = None) -> bool:
    """Trigger UAC prompt to relaunch the app with Administrator privileges."""
    if os.name != "nt":
        return False
    target = script_path or os.path.abspath(sys.argv[0])
    params = f'"{target}"'
    if len(sys.argv) > 1:
        extra = " ".join(f'"{arg}"' for arg in sys.argv[1:])
        params = f"{params} {extra}"
    result = ctypes.windll.shell32.ShellExecuteW(
        None,
        "runas",
        sys.executable,
        params,
        os.path.dirname(target),
        1,
    )
    return int(result) > 32


def _hidden_startupinfo() -> subprocess.STARTUPINFO | None:
    if os.name != "nt":
        return None
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    return si


def run_powershell(script: str, timeout: int = 25) -> CommandResult:
    """Execute a PowerShell command safely without popping up a console window."""
    wrapped = (
        "$ErrorActionPreference = 'Stop'; "
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        f"{script}"
    )
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                wrapped,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            startupinfo=_hidden_startupinfo(),
        )
        return CommandResult(
            ok=proc.returncode == 0,
            returncode=proc.returncode,
            stdout=proc.stdout.strip(),
            stderr=proc.stderr.strip(),
        )
    except subprocess.TimeoutExpired:
        return CommandResult(
            ok=False,
            returncode=-1,
            stdout="",
            stderr=f"Command timed out after {timeout}s.",
        )
    except Exception as exc:
        return CommandResult(ok=False, returncode=-1, stdout="", stderr=str(exc))


def run_powershell_json(script: str, timeout: int = 25) -> tuple[Any, str | None]:
    """Run PowerShell script returning ConvertTo-Json output and parse it."""
    res = run_powershell(script, timeout=timeout)
    if not res.ok:
        return None, res.stderr or "PowerShell error"
    if not res.stdout:
        return [], None
    try:
        data = json.loads(res.stdout)
        return data, None
    except json.JSONDecodeError as exc:
        return None, f"JSON parse error: {exc}"


def run_cmd(args: list[str], timeout: int = 20) -> CommandResult:
    """Run a native Windows command directly."""
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            startupinfo=_hidden_startupinfo(),
        )
        return CommandResult(
            ok=proc.returncode == 0,
            returncode=proc.returncode,
            stdout=proc.stdout.strip(),
            stderr=proc.stderr.strip(),
        )
    except subprocess.TimeoutExpired:
        return CommandResult(
            ok=False,
            returncode=-1,
            stdout="",
            stderr=f"Command timed out after {timeout}s.",
        )
    except Exception as exc:
        return CommandResult(ok=False, returncode=-1, stdout="", stderr=str(exc))
