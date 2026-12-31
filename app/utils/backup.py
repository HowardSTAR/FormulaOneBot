"""Check the PostgreSQL dump published by the host restore job."""
import json
import os
import time
from pathlib import Path

from app.db import db
from app.utils.backup_files import checksum, verify_backup


def backup_directory():
    return Path(os.getenv("BACKUP_DIR") or db.data_dir / "backups") / "postgres"


def create_backup():
    directory = backup_directory()
    latest = max(directory.glob("backup_*.json"), default=None)
    if latest is None:
        raise RuntimeError("Missing PostgreSQL backup")
    info = json.loads(latest.read_text())
    archive = latest.with_suffix(".dump")
    if (info["verified"] is not True or not 0 <= time.time() - info["created"] <= 36 * 3600
            or info["name"] != archive.name or info["bytes"] != archive.stat().st_size
            or info["sha256"] != checksum(archive)):
        raise RuntimeError("PostgreSQL backup stale or damaged")
    verify_backup(archive)
    return info


def backup_status():
    directory = backup_directory()
    manifests = sorted(directory.glob('backup_*.json'), reverse=True)
    if not manifests:
        return {'last_verified': None, 'pending_replication': 0, 'last_replicated': None}
    verified = [json.loads(path.read_text(encoding='utf-8')) for path in manifests]
    markers = list(directory.glob('backup_*.replicated'))
    return {'last_verified': verified[0]['created'],
            'pending_replication': sum(not p.with_suffix('.replicated').exists() for p in manifests),
            'last_replicated': max((p.stat().st_mtime for p in markers), default=None)}
