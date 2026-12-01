import json

import pytest

from server_roles_gui import backend
from server_roles_gui.backend import BackendError, Feature


def test_compare_splits_by_name():
    cur = [Feature("DNS Server", "DNS"), Feature("Web Server", "Web-Server")]
    bak = [Feature("DNS Server", "DNS"), Feature("File Services", "File-Services")]
    result = backend.compare(cur, bak)
    assert [f.name for f in result.in_both] == ["DNS"]
    assert [f.name for f in result.only_current] == ["Web-Server"]
    assert [f.name for f in result.only_backup] == ["File-Services"]


def test_load_powershell_backup_with_bom_and_single_item(tmp_path):
    # Windows PowerShell writes a UTF-8 BOM and collapses one-element arrays into an object.
    path = tmp_path / "b.json"
    data = {"BackupSource": "SRV1", "BackupDate": "2026-01-01 10:00:00",
            "RolesAndFeatures": {"Name": "DNS", "DisplayName": "DNS Server"}}
    path.write_text(json.dumps(data), encoding="utf-8-sig")
    backup = backend.load_backup(path)
    assert backup.source == "SRV1"
    assert backup.features == [Feature("DNS Server", "DNS")]


def test_save_then_load_roundtrip(tmp_path):
    path = tmp_path / "sub" / "b.json"
    original = backend.make_backup([Feature("DNS Server", "DNS")])
    backend.save_backup(original, path)
    assert backend.load_backup(path).features == original.features


def test_missing_and_invalid_files(tmp_path):
    with pytest.raises(BackendError):
        backend.load_backup(tmp_path / "nope.json")
    bad = tmp_path / "bad.json"
    bad.write_text("not json")
    with pytest.raises(BackendError):
        backend.load_backup(bad)


def test_install_rejects_unsafe_names():
    with pytest.raises(BackendError):
        backend.install_features([Feature("x", "DNS'; Remove-Item C:\\ -Recurse; '")])


def test_load_export_csv_with_name_column_only(tmp_path):
    # Format produced by PowerShell Export-Csv: quoted, CRLF, only a Name column.
    path = tmp_path / "Roles.csv"
    path.write_bytes(b'\xef\xbb\xbf"Name"\r\n"Web-Server"\r\n"DNS"\r\n"DNS"\r\n\r\n')
    backup = backend.load_backup(path)
    assert [f.name for f in backup.features] == ["DNS", "Web-Server"]


def test_csv_roundtrip_keeps_display_names(tmp_path):
    path = tmp_path / "out.csv"
    backend.save_backup(backend.make_backup([Feature("DNS Server", "DNS")]), path)
    assert backend.load_backup(path).features == [Feature("DNS Server", "DNS")]


def test_csv_without_name_column_is_rejected(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text("Foo\nbar\n")
    with pytest.raises(BackendError):
        backend.load_backup(path)


def test_install_reports_skipped_and_failed_features(monkeypatch):
    output = json.dumps({
        "Success": False, "RestartNeeded": "Yes", "ExitCode": "Success",
        "FeatureResult": {"Name": "DNS", "DisplayName": "DNS Server", "Success": True},
        "Skipped": "PowerShell-ISE",
        "Errors": {"Name": "Bad", "Error": "boom"},
    })
    monkeypatch.setattr(backend, "demo_mode", lambda: False)
    monkeypatch.setattr(backend, "_run_powershell", lambda script: output)
    result = backend.install_features([Feature("DNS Server", "DNS"), Feature("ISE", "PowerShell-ISE")])
    assert [f.name for f in result.skipped] == ["PowerShell-ISE"]
    assert result.errors == [("Bad", "boom")]
    assert result.installed_count == 1 and not result.success
