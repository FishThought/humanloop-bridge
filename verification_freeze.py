"""Private immutable close reports and adapter-only bridge/source sequence bindings."""
import copy
import json
from contracts import digest,wire


class FrozenVerification:
    def __init__(self,runtime):
        self.rt=runtime
        runtime.db.executescript('''CREATE TABLE IF NOT EXISTS frozen_verification (
          run TEXT PRIMARY KEY,task TEXT NOT NULL,body TEXT NOT NULL,hash TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS verification_source_links (
          source TEXT NOT NULL,run TEXT NOT NULL,scope TEXT NOT NULL,body TEXT NOT NULL,hash TEXT NOT NULL,
          PRIMARY KEY(source,run,scope));''')

    def freeze(self,h,t,r):
        if self.rt.db.execute('SELECT run FROM frozen_verification WHERE run=?',(r['run_id'],)).fetchone():return
        origin=dict(external_session_id=h['external_session_id'],task_id=t['task_id'],run_id=r['run_id'],epoch=r['epoch'])
        receipts=[];reasons=[]
        if r.get('close_action')=='finish':
            try:receipts=self.rt.verification.list(t['task_id'])['receipts']
            except (ValueError,OSError,KeyError):reasons.append('receipts_unavailable_at_close')
        receipts=[x for x in receipts if x['run_id']==r['run_id'] and x['epoch']==r['epoch']]
        value=dict(schema_version='humanloop.frozen-verification/v1',origin=origin,
                   captured_bridge_seq=r['end_anchor']['seq'],completion='completed' if r.get('close_action')=='finish' else 'aborted' if r.get('close_action')=='stop' else 'suspended',
                   contract=self.rt.contracts.current(t['task_id']),receipts=receipts,workspace_root=h.get('workspace_dir'),
                   pending_at_close=r.get('unconfirmed_results',0),reason_codes=reasons)
        self.rt.db.execute('INSERT INTO frozen_verification VALUES (?,?,?,?)',(r['run_id'],t['task_id'],wire(value),digest(value)))

    def report(self,run):
        row=self.rt.db.execute('SELECT body,hash FROM frozen_verification WHERE run=?',(run,)).fetchone()
        if not row:return None
        result=json.loads(row['body'])
        if digest(result)!=row['hash']:raise ValueError('frozen_verification_integrity')
        return result

    def bind(self,source_id,source_entry,snapshot,run_id,sequence_map):
        """Trusted adapter only; no HTTP endpoint accepts these values from a browser."""
        report=self.report(run_id)
        if not report or source_entry.get('native_binding')!=report['origin']:raise ValueError('verification_exact_source_origin_required')
        if source_entry.get('scope_id') not in (None,snapshot['scope_id']):raise ValueError('verification_source_scope')
        if not isinstance(sequence_map,dict) or not sequence_map:raise ValueError('verification_explicit_bridge_mapping_required')
        pairs=[]
        for k,v in sequence_map.items():
            if not isinstance(k,str) or not k.isdecimal() or str(int(k))!=k or type(v) is not int or v<0:raise ValueError('verification_sequence_mapping')
            pairs.append((int(k),v))
        pairs.sort()
        if any(a[1]>=b[1] for a,b in zip(pairs,pairs[1:])):raise ValueError('verification_mapping_non_monotonic')
        required={report['captured_bridge_seq']}
        for receipt in report['receipts']:
            required.update(receipt[k] for k in ('result_seq','captured_seq') if type(receipt.get(k)) is int)
        if any(str(k) not in sequence_map for k in required):raise ValueError('verification_receipt_mapping_missing')
        binding=dict(scope_id=snapshot['scope_id'],**{k:snapshot['identity'][k] for k in ('dataset_id','tree_run_id','replay_generation','source_epoch')})
        if max(sequence_map.values())>snapshot['identity']['semantic_seq']:raise ValueError('verification_mapping_not_observed')
        value=dict(schema_version='humanloop.bound-verification/v1',origin=report['origin'],binding=binding,
                   report=report,report_digest=digest(report),mapped_sequences=copy.deepcopy(sequence_map))
        with self.rt.tx():
            old=self.rt.db.execute('SELECT body FROM verification_source_links WHERE source=? AND run=? AND scope=?',(source_id,run_id,snapshot['scope_id'])).fetchone()
            if old:
                if json.loads(old['body'])!=value:raise ValueError('verification_binding_immutable_conflict')
                return value
            self.rt.db.execute('INSERT INTO verification_source_links VALUES (?,?,?,?,?)',(source_id,run_id,snapshot['scope_id'],wire(value),digest(value)))
        return value

    def bound(self,source_id,source_entry,snapshot):
        origin=source_entry.get('native_binding')
        if not origin:return None
        row=self.rt.db.execute('SELECT body,hash FROM verification_source_links WHERE source=? AND run=? AND scope=?',(source_id,origin['run_id'],snapshot['scope_id'])).fetchone()
        if not row:return None
        value=json.loads(row['body'])
        if digest(value)!=row['hash'] or value['origin']!=origin:raise ValueError('verification_bound_integrity')
        return value
