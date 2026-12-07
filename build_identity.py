"""Startup-captured public fingerprints. No keys, runtime databases or source paths."""
import copy
import hashlib
import json
import os
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CAPABILITIES = dict(task_runtime=True, host_events=True, task_delivery=True,
                    slash_command=True, managed_planning=True, free_chat_isolation=True,
                    formal_contracts=True, verification_receipts=True, assistant_jobs=True,
                    decision_contexts=True, advisory_preview=True, architecture_cards=True, code_review=True, step4_views=True, readonly_explanations=True, post_acceptance_study=True)


def fingerprint(root, names):
    h = hashlib.sha256()
    for name in sorted(set(names)):
        p = root / name
        if not p.is_file():
            return None
        h.update(name.encode('utf-8') + b'\0' + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def capture(root=ROOT):
    root = Path(root)
    try:
        version = json.loads((root / 'package.json').read_text(encoding='utf-8'))['version']
    except (OSError, ValueError, KeyError):
        version = 'unknown'
    groups = dict(
        backend=[p.name for p in root.glob('*.py')],
        plugin=[p.relative_to(root).as_posix() for p in (root / 'lib').glob('*.js')],
        reader=['translator/reader_app.js', 'translator/reader.html', 'translator/reader.css', 'translator/reader_step4.js', 'translator/reader_explainer.js', 'translator/reader_study.js'],
        protocol=['translator/protocol-registry.json', 'translator/compiler.py', 'translator/schema.py'])
    return dict(schema='humanloop.build-handshake/v1', runtime_protocol=1,
                package_version=version, pid=os.getpid(), instance_id=uuid.uuid4().hex,
                started_at_unix=time.time(), fingerprints={k: fingerprint(root, v) if v else None for k, v in groups.items()},
                capabilities=dict(CAPABILITIES), reader_schema='humanloop.reader-api/v1')


_LOADED = capture()


def loaded_identity():
    return copy.deepcopy(_LOADED)
