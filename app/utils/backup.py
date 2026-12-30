"""Verified database snapshots with a bounded on-server recovery window."""
import gzip
import shutil
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.db import db
from app.utils.process_lock import ProcessLock
from app.utils.sqlite_backup import checksum, verify_backup, prune_snapshots


def backup_directory():
    root = Path(os.getenv('BACKUP_DIR') or db.db_path.parent / 'backups')
    return root / 'postgres' if db.postgres else root


def create_backup():
    if db.postgres:
        # A separate host job holds restore privileges. The worker checks its output.
        import time
        directory = backup_directory()
        latest = max(directory.glob('backup_*.json'), default=None)
        if latest is None:
            raise RuntimeError("Missing PostgreSQL backup")
        info = json.loads(latest.read_text())
        archive = latest.with_suffix('.dump')
        if (not info['verified'] or time.time() - info['created'] > 36 * 3600
                or info['sha256'] != checksum(archive)):
            raise RuntimeError("PostgreSQL backup stale or damaged")
        return info
    keep = int(os.getenv('BACKUP_KEEP', '3'))
    if keep < 1:
        raise ValueError('BACKUP_KEEP must be positive')
    directory = backup_directory()
    directory.mkdir(parents=True, exist_ok=True)
    with ProcessLock(directory / '.backup.lock'):
        now = datetime.now(timezone.utc)
        path = directory / f"backup_{now.strftime('%Y%m%dT%H%M%S%fZ')}.db.gz"
        # SQLite may create WAL/SHM even for a read-only integrity check.
        # Keep every temporary artifact on this filesystem for atomic publication.
        with tempfile.TemporaryDirectory(prefix='.snapshot-', dir=directory) as work:
            raw = Path(work) / 'snapshot.sqlite.partial'
            partial = Path(work) / 'snapshot.gz.partial'
            uri = db.db_path.resolve().as_uri() + '?mode=ro'
            with closing(sqlite3.connect(uri, uri=True, timeout=30)) as source, closing(sqlite3.connect(raw)) as target:
                source.backup(target)
            verify_backup(raw)
            with raw.open('rb') as source, gzip.open(partial, 'wb', compresslevel=6) as target:
                shutil.copyfileobj(source, target)
            # Check the compressed artifact too, before publishing its manifest.
            verify_backup(partial)
            digest = checksum(partial)
            partial.replace(path)
            manifest = {'name': path.name, 'sha256': digest, 'bytes': path.stat().st_size,
                        'created': now.timestamp(), 'verified': True}
            metadata = Path(work) / 'manifest.json.partial'
            metadata.write_text(json.dumps(manifest), encoding='utf-8')
            metadata.replace(path.with_suffix('.json'))
        clean_old_backups(keep)
        return manifest


def clean_old_backups(keep=3):
    return prune_snapshots(backup_directory(), keep)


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
