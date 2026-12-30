#!/usr/bin/env python3
"""Back up and restore-test via the PostgreSQL container's private Unix socket."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
from datetime import datetime, timezone

DOCKER = ['docker', 'exec', '-i', 'turbotears-pg17']


def pg(*args, **kwargs):
    return subprocess.run(DOCKER + list(args), check=True, timeout=600, **kwargs)


def verified_dump(database, role, target):
    with target.open('xb') as out:
        pg('pg_dump', '-U', 'postgres', '-Fc', '--no-owner', '--no-acl', '-d', database, stdout=out)
        os.fsync(out.fileno())
    probe = 'restore_check_' + secrets.token_hex(8)
    pg('createdb', '-U', 'postgres', '-O', role, probe)
    try:
        with target.open('rb') as src:
            pg('pg_restore', '-U', 'postgres', '--role', role, '--no-owner', '--no-acl',
               '--exit-on-error', '-d', probe, stdin=src)
        result = pg('psql', '-XAt', '-U', 'postgres', '-d', probe, '-v', 'ON_ERROR_STOP=1',
                    '-c', """SELECT max(version)>=12 AND to_regclass('delivery_payloads') IS NOT NULL
                    AND to_regclass('tt_ledger') IS NOT NULL AND to_regclass('users') IS NOT NULL
                    AND NOT EXISTS (SELECT 1 FROM pg_index WHERE NOT indisvalid)
                    FROM schema_migrations""", stdout=subprocess.PIPE)
        if result.stdout.strip() != b't':
            raise RuntimeError('Restored database validation failed')
    finally:
        pg('dropdb', '-U', 'postgres', probe)


def publish(directory, database, role):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / '.lock').open('w') as lock, tempfile.TemporaryDirectory(dir=directory) as work:
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = datetime.now(timezone.utc)
        path = directory / now.strftime('backup_%Y%m%dT%H%M%S%fZ.dump')
        temp = Path(work) / 'verified.dump'
        verified_dump(database, role, temp)
        with temp.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        manifest = {'name': path.name, 'sha256': digest, 'bytes': temp.stat().st_size,
                    'created': now.timestamp(), 'verified': True, 'database': database}
        meta = temp.with_suffix('.json')
        meta.write_text(json.dumps(manifest))
        temp.replace(path)
        meta.replace(path.with_suffix('.json'))
        for older in sorted(directory.glob('backup_*.json'), reverse=True)[3:]:
            if json.loads(older.read_text()).get('database') == database:
                older.with_suffix('.dump').unlink(missing_ok=True)
                older.unlink()
        print(path.name)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', choices=['tt_main', 'tt_rehearsal', 'ttlocal'], default='tt_main')
    parser.add_argument('--directory', type=Path, default=Path('/opt/f1hub/data/backups/postgres'))
    parser.add_argument('--export', type=Path)
    args = parser.parse_args()
    role = 'ttlocal' if args.db == 'ttlocal' else 'ttapp'
    if args.export:
        verified_dump(args.db, role, args.export)
    else:
        publish(args.directory, args.db, role)
