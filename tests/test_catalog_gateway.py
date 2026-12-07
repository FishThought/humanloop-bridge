import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from dsh_catalog import catalog
from preview_gateway import handler
from server import BridgeServer


class CatalogTests(unittest.TestCase):
    def test_all_workspaces_and_sessions_not_capped(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            (home / 'storages/session_projcache/sessions').mkdir(parents=True)
            index = {'tables': {'workspaces': {'w': {'path': 'D:/project', 'title': 'Project', 'sessionIds': ['s%d' % i for i in range(125)]}}}}
            (home / 'storages/workspace.json').write_text(json.dumps(index))
            with patch('dsh_catalog.Path.home', return_value=home.parent):
                # Explicit fixture path avoids any reads from the real user profile.
                import shutil
                shutil.copytree(home / 'storages', home / '.dsh/storages')
                with patch('dsh_catalog.Path.home', return_value=home):
                    result = catalog()
            self.assertEqual(len(result['sessions']), 125)
            self.assertEqual(result['workspaces'][0]['session_count'], 125)
            self.assertNotIn('created_at', result['sessions'][0])

    def test_attach_exact_id_reuse_and_same_workspace_isolation(self):
        with tempfile.TemporaryDirectory() as temp:
            backend = BridgeServer(host='127.0.0.1', port=0, data_dir=Path(temp), auth_enabled=False)
            backend.start_background()
            gateway = ThreadingHTTPServer(('127.0.0.1', 0), handler(backend.base_url))
            thread = threading.Thread(target=gateway.serve_forever, daemon=True)
            thread.start()
            fixtures = {'sessions': [{'id': key, 'title': key, 'workspace_dir': temp} for key in ('a', 'b')]}
            def attach(key):
                req = urllib.request.Request('http://127.0.0.1:%s/api/dsh/attach' % gateway.server_port, data=json.dumps({'external_session_id': key, 'mode': 'off'}).encode(), headers={'Content-Type': 'application/json'})
                with urllib.request.urlopen(req) as response:
                    return json.load(response)
            try:
                with patch('preview_gateway.catalog', return_value=fixtures):
                    a = attach('a')
                    again = attach('a')
                    b = attach('b')
                self.assertEqual(a['host']['host_key'], again['host']['host_key'])
                self.assertTrue(again['reused'])
                self.assertNotEqual(a['host']['host_key'], b['host']['host_key'])
                self.assertEqual(b['host']['external_session_id'], 'b')
                self.assertEqual(backend.app.store.tasks.list_tasks(), [])
                self.assertEqual(backend.app.store.list_sessions(), [])
            finally:
                gateway.shutdown()
                gateway.server_close()
                backend.close()

    def test_single_server_serves_next_ui_and_dsh_catalog_directly(self):
        with tempfile.TemporaryDirectory() as temp:
            backend = BridgeServer(host='127.0.0.1', port=0, data_dir=Path(temp), auth_enabled=False)
            backend.start_background()
            fixtures = {'workspaces': [{'id': 'w1', 'title': 'Demo', 'session_count': 1}], 'sessions': [{'id': 's1', 'title': 'Demo Chat', 'workspace_dir': temp}]}
            try:
                class NoRedirect(urllib.request.HTTPRedirectHandler):
                    def redirect_request(self, req, fp, code, msg, headers, newurl):
                        return None
                opener = urllib.request.build_opener(NoRedirect)
                try:
                    opener.open(backend.base_url + '/?session=hl-abc123', timeout=5)
                    self.fail('expected 302 redirect')
                except urllib.error.HTTPError as exc:
                    self.assertEqual(exc.code, 302)
                    self.assertEqual(exc.headers.get('Location'), '/static/next/index.html?session=hl-abc123')
                with patch('server.dsh_catalog_snapshot', return_value=fixtures):
                    with urllib.request.urlopen(backend.base_url + '/api/dsh/catalog', timeout=5) as resp:
                        self.assertEqual(json.load(resp)['sessions'][0]['id'], 's1')
                    req = urllib.request.Request(
                        backend.base_url + '/api/dsh/attach',
                        data=json.dumps({'external_session_id': 's1'}).encode(),
                        headers={'Content-Type': 'application/json'},
                        method='POST',
                    )
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        attached = json.load(resp)
                    self.assertEqual(attached['host']['external_session_id'], 's1')
                    self.assertFalse(attached['reused'])
            finally:
                backend.close()

    def test_blank_dsh_sessions_excluded_by_default(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            proj = home / 'storages/session_projcache/sessions'
            proj.mkdir(parents=True)
            index = {'tables': {'workspaces': {'w': {'path': 'D:/project', 'title': 'Project', 'sessionIds': ['s-blank', 's-real']}}}}
            (home / 'storages/workspace.json').write_text(json.dumps(index), encoding='utf-8')
            (proj / 's-blank.json').write_text(json.dumps({
                'record': {
                    'identity': {'createdAt': 1796216557906, 'cwd': 'D:/project'},
                    'rows': {'title': {'val': None}, 'sessionListMetadata': {'val': {'blank': True, 'lastPromptAt': None}}},
                }
            }), encoding='utf-8')
            (proj / 's-real.json').write_text(json.dumps({
                'record': {
                    'identity': {'createdAt': 1796216500000, 'cwd': 'D:/project'},
                    'rows': {'title': {'val': 'Real Chat'}, 'sessionListMetadata': {'val': {'blank': False, 'lastPromptAt': 1796216500000}}},
                }
            }), encoding='utf-8')
            filtered = catalog(home=home)
            self.assertEqual([s['id'] for s in filtered['sessions']], ['s-real'])
            self.assertEqual(filtered['workspaces'][0]['session_count'], 1)
            all_sessions = catalog(home=home, include_blank=True)
            self.assertEqual({s['id'] for s in all_sessions['sessions']}, {'s-blank', 's-real'})
            blank = next(s for s in all_sessions['sessions'] if s['id'] == 's-blank')
            self.assertTrue(blank['is_blank'])
