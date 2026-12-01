"""Backup file model and Windows Server feature access (via PowerShell).

The JSON layout is identical to the original ServerRolesMenu.ps1 script, so
backups are interchangeable between the script and this app.
"""
from __future__ import annotations

import csv
import ctypes
import json
import os
import platform
import re
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
DEFAULT_BACKUP_NAME = "ServerRolesBackup.json"

# Feature names come from a user-supplied file and are passed to PowerShell,
# so only accept characters that real feature names use.
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.\-]+$")

_PS_PREFIX = "$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.Encoding]::UTF8;"

_SAMPLE_FEATURES = [
    ("AD-Domain-Services", "Active Directory Domain Services"),
    ("DNS", "DNS Server"),
    ("FileAndStorage-Services", "File and Storage Services"),
    ("File-Services", "File and iSCSI Services"),
    ("NET-Framework-45-Core", ".NET Framework 4.8"),
    ("RSAT", "Remote Server Administration Tools"),
    ("Web-Server", "Web Server (IIS)"),
    ("Windows-Defender", "Windows Defender Antivirus"),
]


class BackendError(RuntimeError):
    pass


@dataclass(frozen=True, order=True)
class Feature:
    display_name: str
    name: str


_demo_installed = {Feature(d, n) for n, d in _SAMPLE_FEATURES[:6]}


@dataclass
class Backup:
    source: str
    date: str
    features: list[Feature]
    powershell_version: str = ""
    os_version: str = ""
    path: Path | None = field(default=None, compare=False)


@dataclass
class Comparison:
    only_current: list[Feature]
    only_backup: list[Feature]
    in_both: list[Feature]


@dataclass
class InstallResult:
    success: bool
    restart_needed: str
    exit_code: str
    failed: list[Feature]
    installed_count: int
    skipped: list[Feature] = field(default_factory=list)  # not available on this server
    errors: list[tuple[str, str]] = field(default_factory=list)  # (feature name, error message)


# --- Pure helpers -----------------------------------------------------------

def compare(current: list[Feature], backup: list[Feature]) -> Comparison:
    current_names = {f.name for f in current}
    backup_names = {f.name for f in backup}
    return Comparison(
        only_current=sorted(f for f in current if f.name not in backup_names),
        only_backup=sorted(f for f in backup if f.name not in current_names),
        in_both=sorted(f for f in current if f.name in backup_names),
    )


def _as_list(value) -> list:
    # PowerShell's ConvertTo-Json collapses one-element arrays into an object.
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _features_from(items) -> list[Feature]:
    features = []
    for item in _as_list(items):
        name = str(item.get("Name") or "").strip()
        if name:
            features.append(Feature(str(item.get("DisplayName") or name), name))
    return sorted(features)


def validate_names(names: list[str]) -> None:
    bad = [n for n in names if not _SAFE_NAME.match(n)]
    if bad:
        raise BackendError("Refusing to install features with invalid names: " + ", ".join(bad))


# --- Backup files -----------------------------------------------------------

def default_backup_path() -> Path:
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()
    return base / DEFAULT_BACKUP_NAME


def computer_name() -> str:
    return os.environ.get("COMPUTERNAME") or socket.gethostname()


def make_backup(features: list[Feature]) -> Backup:
    return Backup(
        source=computer_name(),
        date=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        features=sorted(features),
        powershell_version=_powershell_version(),
        os_version=platform.version(),
    )


def _is_csv(path: Path) -> bool:
    return path.suffix.lower() == ".csv"


def _save_csv(backup: Backup, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, quoting=csv.QUOTE_ALL)
        writer.writerow(["Name", "DisplayName"])
        writer.writerows((f.name, f.display_name) for f in backup.features)
    backup.path = path


def _load_csv(path: Path) -> Backup:
    """Reads a PowerShell Export-Csv role list: a "Name" column, optional "DisplayName"."""
    try:
        with path.open(newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            columns = {(c or "").strip().lower(): c for c in reader.fieldnames or []}
            if "name" not in columns:
                raise BackendError('The CSV file needs a "Name" column with the feature names.')
            name_col, display_col = columns["name"], columns.get("displayname")
            features = {}
            for row in reader:
                name = (row.get(name_col) or "").strip()
                if name:
                    display = (row.get(display_col) or "").strip() if display_col else ""
                    features[name] = Feature(display or name, name)
    except FileNotFoundError:
        raise BackendError(f"Backup file not found: {path}") from None
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise BackendError(f"Could not read CSV file: {e}") from None
    return Backup(
        source=path.stem,
        date=datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        features=sorted(features.values()),
        path=path,
    )


def save_backup(backup: Backup, path: Path) -> None:
    if _is_csv(path):
        return _save_csv(backup, path)
    data = {
        "BackupSource": backup.source,
        "BackupDate": backup.date,
        "PowerShellVersion": backup.powershell_version,
        "OSVersion": backup.os_version,
        "RolesAndFeatures": [
            {"Name": f.name, "DisplayName": f.display_name} for f in backup.features
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    backup.path = path


def load_backup(path: Path) -> Backup:
    if _is_csv(path):
        return _load_csv(path)
    try:
        # utf-8-sig: Windows PowerShell's "UTF8" encoding writes a BOM.
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise BackendError(f"Backup file not found: {path}") from None
    except (OSError, ValueError) as e:
        raise BackendError(f"Could not read backup file: {e}") from None
    if not isinstance(data, dict):
        raise BackendError("Backup file has an unexpected format.")
    return Backup(
        source=str(data.get("BackupSource") or "unknown"),
        date=str(data.get("BackupDate") or ""),
        features=_features_from(data.get("RolesAndFeatures")),
        powershell_version=str(data.get("PowerShellVersion") or ""),
        os_version=str(data.get("OSVersion") or ""),
        path=path,
    )


# --- Windows Server access --------------------------------------------------

def demo_mode() -> bool:
    """Sample data instead of PowerShell, for development on non-Windows hosts."""
    return not IS_WINDOWS or bool(os.environ.get("SERVER_ROLES_DEMO"))


def is_admin() -> bool:
    if demo_mode():
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def relaunch_as_admin() -> bool:
    """Start an elevated copy of this app. Returns True if the request was sent."""
    if not IS_WINDOWS:
        return False
    if getattr(sys, "frozen", False):
        exe, params = sys.executable, ""
    else:
        exe = sys.executable
        params = subprocess.list2cmdline(["-m", "server_roles_gui"])
    return ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1) > 32


def _run_powershell(script: str) -> str:
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WINDOWS else {}
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-Command", _PS_PREFIX + script],
            capture_output=True, text=True, encoding="utf-8", errors="replace", **kwargs,
        )
    except FileNotFoundError:
        raise BackendError("powershell.exe was not found on this system.") from None
    if proc.returncode != 0:
        raise BackendError((proc.stderr or proc.stdout).strip() or "PowerShell command failed.")
    return proc.stdout


def _powershell_version() -> str:
    if demo_mode():
        return "demo"
    try:
        return _run_powershell("$PSVersionTable.PSVersion.ToString()").strip()
    except BackendError:
        return ""


def check_environment() -> None:
    if demo_mode():
        return
    _run_powershell("if (-not (Get-Module -ListAvailable -Name ServerManager)) { throw "
                    "'The ServerManager module is not available. This tool requires Windows Server.' }")


def get_installed_features() -> list[Feature]:
    if demo_mode():
        return sorted(_demo_installed)
    out = _run_powershell(
        "Get-WindowsFeature | Where-Object { $_.Installed } | "
        "Select-Object Name, DisplayName | ConvertTo-Json -Compress"
    )
    if not out.strip():
        return []
    try:
        return _features_from(json.loads(out))
    except ValueError as e:
        raise BackendError(f"Unexpected output from Get-WindowsFeature: {e}") from None


def install_features(features: list[Feature]) -> InstallResult:
    names = [f.name for f in features]
    validate_names(names)
    if demo_mode():
        _demo_installed.update(features)
        return InstallResult(True, "No", "Success", [], len(names))
    quoted = ",".join(f"'{n}'" for n in names)
    # One unknown name makes Install-WindowsFeature reject the whole batch, so unavailable
    # features are skipped up front, and if the batch still fails each feature is tried alone.
    out = _run_powershell(
        f"$names = @({quoted}); "
        "$avail = @(Get-WindowsFeature | ForEach-Object { $_.Name }); "
        "$valid = @($names | Where-Object { $avail -contains $_ }); "
        "$skipped = @($names | Where-Object { $avail -notcontains $_ }); "
        "$results = @(); $errors = @(); $restart = 'No'; $ok = $true; $exit = ''; "
        "function Collect($r) { "
        "if ($r.RestartNeeded -eq 'Yes') { $global:restart = 'Yes' }; "
        "if (-not $r.Success) { $global:ok = $false }; $global:exit = [string]$r.ExitCode; "
        "$global:results += @($r.FeatureResult | ForEach-Object { "
        "[pscustomobject]@{ Name = $_.Name; DisplayName = $_.DisplayName; Success = [bool]$_.Success } }) }; "
        "if ($valid.Count -gt 0) { try { Collect (Install-WindowsFeature -Name $valid -IncludeManagementTools) } "
        "catch { $results = @(); $ok = $true; foreach ($n in $valid) { try { "
        "Collect (Install-WindowsFeature -Name $n -IncludeManagementTools) } "
        "catch { $ok = $false; $errors += [pscustomobject]@{ Name = $n; Error = $_.Exception.Message } } } } }; "
        "[pscustomobject]@{ Success = $ok; RestartNeeded = $restart; ExitCode = $exit; "
        "FeatureResult = $results; Skipped = $skipped; Errors = $errors } | ConvertTo-Json -Depth 4 -Compress"
    )
    try:
        data = json.loads(out)
    except ValueError as e:
        raise BackendError(f"Unexpected output from Install-WindowsFeature: {e}") from None
    results = _as_list(data.get("FeatureResult"))
    failed = [r for r in results if not r.get("Success")]
    display = {f.name: f.display_name for f in features}
    skipped = [Feature(display.get(n, n), n) for n in _as_list(data.get("Skipped"))]
    errors = [(str(e.get("Name")), str(e.get("Error"))) for e in _as_list(data.get("Errors"))]
    return InstallResult(
        success=bool(data.get("Success")) and not errors,
        restart_needed=str(data.get("RestartNeeded") or ""),
        exit_code=str(data.get("ExitCode") or ""),
        failed=_features_from(failed),
        installed_count=len(results) - len(failed),
        skipped=sorted(skipped),
        errors=errors,
    )
