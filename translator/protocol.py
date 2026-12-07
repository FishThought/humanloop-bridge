"""Pinned server/client template registry, including an immutable old template."""
import hashlib
import json
from pathlib import Path
from distiller.signals import digest

ROOT=Path(__file__).resolve().parent


def template(protocol='imperative',few_shot=False):
    key='declarative_fewshot' if protocol=='declarative' and few_shot else protocol
    if protocol not in ('imperative','declarative') or protocol=='imperative' and few_shot:raise ValueError('unknown_protocol_variant')
    entry=json.loads((ROOT/'protocol-registry.json').read_text(encoding='utf-8'))[key]
    for name,sha in entry['files'].items():
        if hashlib.sha256((ROOT/name).read_bytes()).hexdigest()!=sha:raise ValueError('template_source_hash_mismatch:'+name)
    if protocol=='imperative':
        snapshot=ROOT/'baselines/v1.2.1'
        for name,sha in json.loads((snapshot/'manifest.json').read_text(encoding='utf-8')).items():
            if hashlib.sha256((snapshot/name).read_bytes()).hexdigest()!=sha:raise ValueError('baseline_snapshot_changed:'+name)
    text=(ROOT/entry['prompt']).read_text(encoding='utf-8')+'\ncontract='+(ROOT/entry['contract']).read_text(encoding='utf-8').strip()
    if entry['examples']:text+='\nfew_shots='+(ROOT/entry['examples']).read_text(encoding='utf-8').strip()
    if digest(text)!=entry['sha256']:raise ValueError('template_content_hash_mismatch')
    return dict(entry,key=key,system_text=text)
