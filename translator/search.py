# coding: utf-8
"""Snapshot-scoped CJK tokens plus literal substring confirmation, no raw secrets."""
import json
import re
import unicodedata
from distiller.signals import wire
from distiller.packet import _refs


def normalized(value):return unicodedata.normalize('NFKC',str(value)).casefold()
def terms(value):
    value=normalized(value);out=set(re.findall(r'[a-z0-9_./:\\-]+',value))
    for run in re.findall(r'[\u3400-\u9fff]+',value):
        out.update(run);out.update(run[i:i+2] for i in range(len(run)-1))
    return sorted(out)


class SearchIndex:
    def __init__(self,store):
        self.store=store
        with store.lock,store.db:
            store.db.executescript('''CREATE TABLE IF NOT EXISTS reader_search (snapshot_id TEXT NOT NULL,node_id TEXT NOT NULL,body TEXT NOT NULL,text TEXT NOT NULL,PRIMARY KEY(snapshot_id,node_id));
              CREATE TABLE IF NOT EXISTS reader_terms (snapshot_id TEXT NOT NULL,term TEXT NOT NULL,node_id TEXT NOT NULL,PRIMARY KEY(snapshot_id,term,node_id));''')

    def index(self,snapshot,facts):
        sid=snapshot['snapshot_id']
        with self.store.lock,self.store.db:
            for n in snapshot['tree']['nodes']:
                refs=set(n.get('refs',[]))
                objects=[str(a['path']) for a in facts['artifacts'] if refs&set(a['source_refs'])]
                errors=[str(code) for issue in facts['unresolved_issues'] if refs&set(issue['source_refs']) for code in issue['http']]
                text=' '.join([n.get('title',''),n.get('outcome_line',''),n.get('status','')]+objects+errors)
                body=dict(snapshot_id=sid,node_id=n['id'],title=n['title'],status=n['status'],objects=objects,error_codes=errors)
                self.store.db.execute('INSERT OR REPLACE INTO reader_search VALUES (?,?,?,?)',(sid,n['id'],wire(body),normalized(text)))
                self.store.db.execute('DELETE FROM reader_terms WHERE snapshot_id=? AND node_id=?',(sid,n['id']))
                self.store.db.executemany('INSERT INTO reader_terms VALUES (?,?,?)',[(sid,t,n['id']) for t in terms(text)])

    def query(self,snapshot,query,limit=30):
        q=normalized(query.strip())
        if not 1<=len(q)<=120 or not 1<=limit<=100:raise ValueError('invalid_search_query')
        ts=terms(q);sid=snapshot['snapshot_id']
        with self.store.lock:
            # Short or punctuation-heavy queries use literal LIKE, still version scoped.
            escaped=q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
            cjk=[t for t in ts if re.fullmatch(r'[\u3400-\u9fff]{1,2}',t)]
            if cjk:
                marks=','.join('?' for _ in cjk)
                sql="SELECT body FROM reader_search WHERE snapshot_id=? AND node_id IN (SELECT node_id FROM reader_terms WHERE snapshot_id=? AND term IN ("+marks+") GROUP BY node_id HAVING COUNT(*)=?) AND text LIKE ? ESCAPE '\\' ORDER BY node_id LIMIT ?"
                rows=self.store.db.execute(sql,[sid,sid]+cjk+[len(cjk),'%'+escaped+'%',limit]).fetchall()
            else:rows=self.store.db.execute("SELECT body FROM reader_search WHERE snapshot_id=? AND text LIKE ? ESCAPE '\\' ORDER BY node_id LIMIT ?",(sid,'%'+escaped+'%',limit)).fetchall()
        return dict(snapshot_id=sid,query=query,items=[json.loads(r[0]) for r in rows],tokenization='CJK_1_2gram_with_literal_LIKE_confirmation',query_terms=ts)
