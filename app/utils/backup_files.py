"""Standard-library backup validation shared by the server and Windows downloader."""
import hashlib
import json
from pathlib import Path
import re


SNAPSHOT = re.compile(r'backup_[0-9]{8}T[0-9]{12}Z\.dump')


def prune_snapshots(directory: Path, keep: int) -> int:
    """Rotate only published snapshots, ordered by the UTC timestamp in the name."""
    if keep < 1:
        raise ValueError('Backup retention must be positive')
    files = sorted((p for p in directory.glob('backup_*.dump')
                    if SNAPSHOT.fullmatch(p.name)), reverse=True)
    if len(files) <= keep:
        return 0
    # Validate the entire set before deleting anything. Never follow links or
    # count an incomplete publication toward the recovery window.
    for index, path in enumerate(files):
        meta = path.with_suffix('.json')
        if path.is_symlink() or meta.is_symlink() or not path.is_file() or not meta.is_file():
            raise ValueError('Incomplete backup publication')
        info = json.loads(meta.read_text(encoding='utf-8'))
        if (info.get('name') != path.name or info.get('verified') is not True
                or info.get('bytes') != path.stat().st_size):
            raise ValueError('Invalid backup metadata')
        if index < keep and checksum(path) != info.get('sha256'):
            raise ValueError('Retained backup checksum mismatch')
    for path in files[keep:]:
        path.unlink()
        for suffix in ('.json', '.replicated'):
            path.with_suffix(suffix).unlink(missing_ok=True)
    return len(files) - keep


def checksum(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify_backup(path):
    """Check the format locally. The server verifies each dump by restoring it."""
    with Path(path).open("rb") as stream:
        if stream.read(5) != b"PGDMP":
            raise RuntimeError("Expected a PostgreSQL custom-format dump")
