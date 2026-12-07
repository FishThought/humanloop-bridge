"""Shared static assets for offline and authenticated observer views."""
from pathlib import Path

CSS='''body{background:#101725;color:#edf2fa;font:16px system-ui;margin:24px}button,select{padding:9px;margin:5px}main{display:grid;grid-template-columns:minmax(0,1.2fr) minmax(0,1fr);gap:18px}article,details[data-node-id]{border-left:3px solid #567493;margin:9px 0;padding:12px;background:#1a293e}summary{cursor:pointer}small{color:#a6bed7}pre{white-space:pre-wrap;overflow-wrap:anywhere}input[type=range]{width:95%}.changed{border-color:#64b4ff;box-shadow:inset 2px 0 #64b4ff}.change-badge{display:inline-block;font-size:12px;margin-left:8px;padding:3px 6px;background:#304d67;border-radius:5px}.boundary-badge{color:#ffd591;border:1px solid #7b6748;border-radius:5px;padding:8px}.intent-children{padding-left:14px}nav button{font-size:12px}#caption{font-size:18px;color:#bde4ff}@media(max-width:760px){main{display:block}}'''


def shared_script():return Path(__file__).with_name('view.js').read_text(encoding='utf-8')
