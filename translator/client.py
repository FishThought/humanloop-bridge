"""One POST per job, then only query; transport uncertainty never auto-resubmits."""
import json
import time
from pathlib import Path
from urllib.parse import urlparse,quote
from urllib.request import Request,urlopen,ProxyHandler,build_opener
from urllib.error import HTTPError,URLError
from distiller.signals import wire
from .prompt import REVISION,prompt_hash
from .protocol import template


class BridgeClient:
    def __init__(self,descriptor,protocol='imperative',few_shot=False):
        p=Path(descriptor)
        if not p.is_file():raise ValueError('host_bridge_descriptor_missing: '+str(p.resolve()))
        d=json.loads(p.read_text(encoding='utf-8'));u=urlparse(d['url'])
        if u.scheme!='http' or u.hostname!='127.0.0.1' or not u.port or u.path or u.query or u.fragment or u.username:raise ValueError('invalid_loopback_descriptor')
        self.url=d['url'];self.token=d['token'];self.instance=d['instance_id'];self.opener=build_opener(ProxyHandler({}))
        h=self.request('GET','/v1/health')
        if h.get('instance_id')!=self.instance or h.get('pid')!=d.get('pid'):raise ValueError('stale_bridge_descriptor')
        self.template=template(protocol,few_shot)
        if protocol=='imperative':
            if h.get('prompt_revision')!=self.template['revision'] or h.get('prompt_sha')!=self.template['sha256']:raise ValueError('host_prompt_revision_or_hash_mismatch')
        else:
            t=h.get('protocols',{}).get(self.template['revision'],{})
            if t.get('protocol')!=protocol or t.get('prompt_sha')!=self.template['sha256']:raise ValueError('host_protocol_template_unavailable_reload_lab_only')
            if t.get('compiler_revision')!=self.template.get('compiler_revision'):raise ValueError('host_compiler_revision_mismatch_reload_lab_only')

    def request(self,method,path,body=None):
        raw=wire(body).encode('utf-8') if body is not None else None
        req=Request(self.url+path,data=raw,method=method,headers={'Authorization':'Bearer '+self.token,**({'Content-Type':'application/json'} if raw else {})})
        with self.opener.open(req,timeout=12) as response:
            data=response.read(131073)
            if len(data)>131072:raise ValueError('bridge_response_limit')
            return json.loads(data.decode('utf-8'))

    def selection(self,sid):return self.request('GET','/v1/host-selection?host_session_id='+quote(sid,safe=''))
    def cancel(self,jid):return self.request('POST','/v1/jobs/'+jid+'/cancel')
    def invoke(self,body,on_job=None):
        jid=body['job_id']
        if on_job:on_job(jid)
        uncertain=False
        try:result=self.request('POST','/v1/jobs',body)
        except HTTPError:raise
        except (OSError,URLError,TimeoutError):result=None;uncertain=True
        deadline=time.monotonic()+body['timeout_ms']/1000+15
        while result is None or result['state'] in ('queued','running'):
            if time.monotonic()>=deadline:raise ValueError('job_status_uncertain_no_resubmit:'+jid)
            time.sleep(.1)
            try:result=self.request('GET','/v1/jobs/'+jid)
            except HTTPError as e:
                if not uncertain or e.code!=404:raise
                # A POST lost before admission is different from a failed call;
                # do not silently generate another billable attempt.
                raise ValueError('job_admission_uncertain:'+jid)
        return result
