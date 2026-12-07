"""Read-only inventory of this OS user's dsh workspaces and sessions."""
from __future__ import annotations
from datetime import datetime, timezone
import json
from pathlib import Path


def iso(value):
    if isinstance(value, (float, int)):
        return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat()
    return value if isinstance(value, str) else None


def catalog(home=None, include_blank=False):
    home = Path(home) if home else Path.home() / '.dsh'
    errors = []
    def read(p):
        try:
            return json.loads(p.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError) as exc:
            errors.append({'path': str(p), 'error': str(exc)})
            return {}
    store = read(home / 'storages/workspace.json')
    workspaces = []
    sessions = {}
    archived = set(store.get('global', {}).get('archivedSessionIds', []))
    for wid, w in store.get('tables', {}).get('workspaces', {}).items():
        workspaces.append({'id': wid, 'title': w.get('title') or w.get('path'), 'path': w.get('path'), 'created_at': w.get('createdAt')})
        for sid in w.get('sessionIds', []):
            sessions[sid] = {'id': sid, 'title': sid, 'workspace_id': wid, 'workspace_dir': w.get('path'), 'archived': sid in archived}
    for p in sorted((home / 'storages/session_projcache/sessions').glob('*.json')):
        obj = read(p).get('record', {})
        rows = obj.get('rows', {})
        identity = obj.get('identity', {})
        def val(name, default=None):
            field = rows.get(name, {})
            return field.get('val', default) if isinstance(field, dict) else default
        sid = p.stem
        meta = val('sessionListMetadata') or {}
        s = sessions.setdefault(sid, {'id': sid, 'archived': sid in archived})
        s.update(title=val('title') or sid, created_at=iso(identity.get('createdAt')),
                 workspace_dir=s.get('workspace_dir') or identity.get('cwd'),
                 last_active_at=iso(meta.get('lastPromptAt')),
                 is_subagent=bool(val('subagent')),
                 is_blank=bool(meta.get('blank')))
    for p in (home / 'sessions').glob('*/*/session*.jsonl*'):
        if p.is_symlink() or not p.is_file():
            continue
        sid = p.parent.name
        s = sessions.setdefault(sid, {'id': sid, 'title': sid, 'archived': sid in archived})
        s['log_path'] = str(p)
    if not include_blank:
        sessions = {sid: s for sid, s in sessions.items() if not s.get('is_blank')}
    for s in sessions.values():
        path = s.get('workspace_dir')
        match = next((w for w in workspaces if (w.get('path') or '').lower() == (path or '').lower()), None) if path else None
        if path and not match:
            match = {'id': 'path:' + path, 'title': Path(path.replace('\\', '/')).name, 'path': path}
            workspaces.append(match)
        s['workspace_id'] = match['id'] if match else s.get('workspace_id', 'unknown')
    if any(s['workspace_id'] == 'unknown' for s in sessions.values()):
        workspaces.append({'id': 'unknown', 'title': '工作区未知', 'path': None})
    for w in workspaces:
        w['session_count'] = sum(s['workspace_id'] == w['id'] for s in sessions.values())
    return {'workspaces': workspaces, 'sessions': list(sessions.values()), 'errors': errors,
            'source': str(home), 'scope': '当前系统用户的 dsh 本地工作区索引、会话投影缓存与日志目录；包含归档及子会话'}
