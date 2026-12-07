"""Explicit offline overflow publication. Caller must rebuild/redact trusted facts."""
import hashlib
import os
import shutil
import tempfile
from pathlib import Path
from .brief_budget import overflow_bytes,validate_bound_brief


def publish_overflow(result,target,expected_digest,expected_binding_digest):
    validate_bound_brief(result,expected_digest,expected_binding_digest)
    if result.get('privacy')!='known_labeled_patterns_redacted_not_guaranteed_complete':raise ValueError('redacted_reader_export_required')
    encoded=overflow_bytes(result)
    target=Path(target).absolute()
    if any(p.is_symlink() for p in [target]+list(target.parents)):raise ValueError('overflow_symlink_forbidden')
    if not target.parent.is_dir():raise ValueError('overflow_parent_directory_required')
    manifest=[dict(path=h+'.json',bytes=len(data),sha256=hashlib.sha256(data).hexdigest(),
                   export_schema=result['schema_version']) for h,data in sorted(encoded.items())]

    def verify(folder):
        if not folder.is_dir() or folder.is_symlink():raise ValueError('overflow_directory_required')
        if {p.name for p in folder.iterdir()}!={m['path'] for m in manifest}:raise ValueError('overflow_file_inventory_mismatch')
        for m in manifest:
            p=folder/m['path']
            if p.is_symlink() or not p.is_file():raise ValueError('overflow_symlink_forbidden')
            with p.open('rb') as stream:data=stream.read(m['bytes']+1)
            if len(data)!=m['bytes'] or hashlib.sha256(data).hexdigest()!=m['sha256']:raise ValueError('overflow_file_integrity_error')

    if target.exists():verify(target);return manifest
    stage=Path(tempfile.mkdtemp(prefix='.overflow-',dir=str(target.parent)))
    try:
        for h,data in encoded.items():
            with (stage/(h+'.json')).open('xb') as out:
                out.write(data);out.flush();os.fsync(out.fileno())
        verify(stage)
        try:os.rename(str(stage),str(target))
        except OSError:
            if not target.exists():raise
            verify(target)
        verify(target)
    finally:
        if stage.exists():shutil.rmtree(str(stage))
    return manifest
