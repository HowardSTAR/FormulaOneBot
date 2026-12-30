"""Local restore tests use generated snapshots and disposable age identities only."""
import asyncio
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tarfile
import time
from unittest.mock import Mock

import pytest

from app.utils import backup
from scripts import recovery_backup as recovery


@pytest.fixture
def client(tmp_path, monkeypatch):
    folder = tmp_path / "archives"
    folder.mkdir()
    monkeypatch.setattr(recovery, "STATE", tmp_path / "state")
    monkeypatch.setattr(recovery, "report_stale", Mock())
    opts = {"destination": str(folder), "age": shutil.which("age") or "age",
            "ssh_identity": str(tmp_path / "unused"), "time": "03:00",
            "recovery_identity": str(tmp_path / "test.agekey")}
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"age_recipient": "age1test", "user": "test", "host": "example.invalid",
                                  "known_hosts": "unused", "port": 22, "mac": opts}))
    return recovery.Backup(config, "mac")


def daily(client):
    return client.destination / f"backup_f1-mac-{date.today().isoformat()}.tar.gz.age"


def sample(tmp_path, invalid_fk=False, age_hours=0, linked=False):
    path = tmp_path / "data.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("CREATE TABLE a(x INTEGER PRIMARY KEY); CREATE TABLE b(x REFERENCES a(x));")
        if invalid_fk:
            db.execute("INSERT INTO b VALUES(3)")
            db.commit()
    stamp = datetime.now(timezone.utc) - timedelta(hours=age_hours)
    metadata = json.dumps({"format": 1, "created_utc": stamp.isoformat()}).encode("utf-8")
    stream = BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, payload in [("backup-info.json", metadata), ("f1hub/data/bot.db", path.read_bytes()),
                              ("../unwanted", b"do not unpack")]:
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            if linked and name.endswith(".db"):
                member.type = tarfile.SYMTYPE
                member.linkname = "../unwanted"
            archive.addfile(member, BytesIO(payload))
    stream.seek(0)
    return stream


@pytest.mark.skipif(not (shutil.which("age") and shutil.which("age-keygen")), reason="optional local age CLI")
def test_real_encrypted_snapshot_can_be_restored_and_tampering_is_rejected(client, tmp_path, monkeypatch):
    # No SSH, real backup, real identities or service credentials are involved.
    monkeypatch.setattr(recovery.tempfile, "tempdir", str(tmp_path))
    subprocess.run([client.age_keygen, "-o", str(client.age_identity)], capture_output=True, check=True)
    public = subprocess.check_output([client.age_keygen, "-y", str(client.age_identity)], text=True).strip()
    encrypted = subprocess.run([client.age, "--encrypt", "-r", public], input=sample(tmp_path).getvalue(),
                               capture_output=True, check=True).stdout
    daily(client).write_bytes(encrypted)
    client.verify_latest()
    assert client.verification_stamp.exists()
    before = client.verification_stamp.stat().st_mtime_ns
    daily(client).write_bytes(encrypted[:-10])
    with pytest.raises(recovery.BackupError, match="decryption_failed"):
        client.verify_latest()
    assert client.verification_stamp.stat().st_mtime_ns == before
    assert not list(tmp_path.glob("turbotears-check-*")) and not (tmp_path / "unwanted").exists()


@pytest.mark.parametrize("kwargs,expected", [
    ({"invalid_fk": True}, "sqlite_foreign_keys"),
    ({"linked": True}, "invalid_archive"),
    ({"age_hours": 37}, "stale_snapshot"),
])
def test_bad_restore_is_never_marked_verified(client, tmp_path, monkeypatch, kwargs, expected):
    archive = sample(tmp_path, **kwargs)
    daily(client).write_bytes(b"synthetic")
    client.age_identity.touch()
    monkeypatch.setattr(recovery.subprocess, "run", lambda *args, **kw: kw["stdout"].write(archive.read()))
    monkeypatch.setattr(recovery.tempfile, "tempdir", str(tmp_path))
    with pytest.raises(recovery.BackupError, match=expected):
        client.verify_latest()
    assert not client.verification_stamp.exists()
    assert not list(tmp_path.glob("turbotears-check-*")) and not (tmp_path / "unwanted").exists()


def test_bounded_retries_and_age_warning_only_once(client, monkeypatch, caplog):
    wait = Mock()
    monkeypatch.setattr(recovery.clock, "sleep", wait)
    reason = recovery.classify_ssh(b"Connection refused! private.test host details")
    client._export = Mock(side_effect=recovery.BackupError(reason))
    with pytest.raises(recovery.BackupError, match="ssh_network"):
        client.pull()
    assert client._export.call_count == len(recovery.RETRY_DELAYS) + 1
    assert [call.args[0] for call in wait.call_args_list] == list(recovery.RETRY_DELAYS)
    assert "private.test" not in caplog.text and "ssh_network" in caplog.text
    recovery.report_stale.assert_called_once_with("missing_backup")


def test_errors_are_classified_with_no_command_or_remote_diagnostics(client, monkeypatch, caplog):
    secret = "sensitive-host-detail"
    assert recovery.classify_ssh(f"Host key verification failed. {secret}".encode()) == "ssh_host_key"
    assert recovery.classify_ssh(b"Backup export failed: BlockingIOError") == "export_busy"
    assert recovery.classify_ssh(b"Permission denied") == "ssh_identity"
    monkeypatch.setattr(recovery.sys, "argv", ["recovery_backup.py", "pull"])
    monkeypatch.setattr(recovery, "Backup", lambda *_: client)
    client._export = Mock(side_effect=subprocess.CalledProcessError(1, ["age", secret]))
    assert recovery.main() == 1
    client._export.assert_called_once()
    assert secret not in caplog.text and "process_failed" in caplog.text


def test_check_age_ignores_partial_other_devices_and_empty_files(client):
    (client.destination / "backup_f1-windows-2026-01-03.tar.gz.age").write_bytes(b"other")
    (client.destination / "backup_f1-mac-2026-01-03.tar.gz.age.partial").write_bytes(b"partial")
    path = daily(client)
    path.touch()
    with pytest.raises(recovery.BackupError, match="missing_backup"):
        client.check_age()
    path.write_bytes(b"sample")
    assert client.check_age() == path
    old = time.time() - 36 * 3600 - 1
    os.utime(path, (old, old))
    with pytest.raises(recovery.BackupError, match="stale_backup"):
        client.check_age()


def test_restore_drill_is_periodic_and_does_not_repeat_export(client):
    daily(client).write_bytes(b"sample")
    client.verify_latest = Mock()
    client.pull()
    client.verify_latest.assert_called_once()
    client.verification_stamp.parent.mkdir()
    client.verification_stamp.touch()
    client.pull()
    client.verify_latest.assert_called_once()
    old = time.time() - recovery.VERIFY_PERIOD - 1
    os.utime(client.verification_stamp, (old, old))
    client.pull()
    assert client.verify_latest.call_count == 2


@pytest.mark.parametrize("fail", [False, True])
@pytest.mark.sqlite
async def test_server_snapshot_cleans_sqlite_sidecars_even_on_error(db_session, tmp_path, monkeypatch, fail):
    directory = tmp_path / "snapshots"
    monkeypatch.setenv("BACKUP_DIR", str(directory))
    verify = backup.verify_backup

    def simulate_sidecars(path: Path):
        verify(path)
        for suffix in ("-wal", "-shm"):
            path.with_name(path.name + suffix).touch()
        if fail:
            raise RuntimeError("verification failed")

    monkeypatch.setattr(backup, "verify_backup", simulate_sidecars)
    if fail:
        with pytest.raises(RuntimeError, match="verification failed"):
            await asyncio.to_thread(backup.create_backup)
    else:
        await asyncio.to_thread(backup.create_backup)
    assert not any(path.is_dir() or ".partial" in path.name for path in directory.iterdir())
    assert len(list(directory.glob("backup_*.db.gz"))) == int(not fail)


def test_postgres_archive_requires_restore_record_and_matching_bytes(tmp_path):
    import hashlib
    dump = b"PGDMP" + bytes(range(256)) * 3

    def archive_bytes(payload):
        metadata = json.dumps({
            "format": 2, "created_utc": datetime.now(timezone.utc).isoformat(),
            "postgres_checks": ["pg_restore"], "sha256": hashlib.sha256(dump).hexdigest(),
        }).encode()
        stream = BytesIO()
        with tarfile.open(fileobj=stream, mode="w:gz") as archive:
            for name, body in [("backup-info.json", metadata), ("f1hub/data/bot.dump", payload)]:
                member = tarfile.TarInfo(name)
                member.size = len(body)
                archive.addfile(member, BytesIO(body))
        stream.seek(0)
        return stream

    recovery.check_snapshot(archive_bytes(dump), tmp_path)
    bad = tmp_path / "corrupt"
    bad.mkdir()
    with pytest.raises(recovery.BackupError, match="invalid_snapshot"):
        recovery.check_snapshot(archive_bytes(dump[:-1] + b"!"), bad)
