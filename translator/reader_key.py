"""Private persisted export key. Rebuilders read the same key, never export it."""
import os
import secrets
import tempfile
from pathlib import Path


def load_reader_key(snapshot_path,create=False):
    if snapshot_path is None:raise ValueError('persistent_snapshot_source_required')
    path=Path(snapshot_path).parent/'reader-facts.key'
    if path.is_symlink():raise ValueError('reader_key_symlink_forbidden')
    if not path.exists() and create:
        fd,name=tempfile.mkstemp(prefix='.reader-key-',dir=str(path.parent))
        try:
            with os.fdopen(fd,'wb') as out:
                out.write(secrets.token_bytes(32));out.flush();os.fsync(out.fileno())
            # Atomic no-replace publication; another creator may win safely.
            try:os.link(name,str(path))
            except FileExistsError:pass
        finally:Path(name).unlink()
    if path.is_symlink() or not path.is_file():raise ValueError('persistent_reader_key_missing')
    with path.open('rb') as stream:key=stream.read(33)
    if len(key)!=32:raise ValueError('invalid_reader_fact_key')
    return key
