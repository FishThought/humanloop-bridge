"""Evidence-scoped advisory overrides, never a tool gate."""
import copy
import ntpath
import posixpath
import re
from distiller.packet import _refs
from .alignment import criteria_availability,normalize_assessment


def canonical(path):
    if not isinstance(path,str):return None
    module=ntpath if re.match(r'^[A-Za-z]:[\\/]',path) else posixpath
    if not module.isabs(path):return None
    return module.normcase(module.normpath(path))


class Sentinel:
    def __init__(self):
        self.failures={};self.cooldown={};self.batch=0

    def apply(self,packet,proposal,sensitivity='quiet_guard'):
        if sensitivity not in ('quiet_guard','proactive_patrol'):raise ValueError('invalid_sensitivity')
        p=copy.deepcopy(proposal);p['alignment_check']=normalize_assessment(packet,p['alignment_check']);a=p['alignment_check'];findings=[];self.batch+=1
        boundaries=packet['task'].get('boundaries',[])
        for b in packet['delta_blocks']:
            for c in b['changes']:
                target=canonical(c['path'])
                for rule in boundaries:
                    protected=[canonical(x) for x in rule.get('protected_paths',[])]
                    allowed=canonical(rule.get('allowed_write_root'))
                    if not protected and not allowed:continue
                    if target is None or rule.get('canonical_paths_confirmed') is not True:
                        findings.append(dict(kind='indeterminate_boundary',scope_id=rule['id'],note='记录不足以确认 canonical path 或 symlink；未判定越界',evidence_refs=c['source_refs']))
                        continue
                    outside=bool(allowed and target!=allowed and not target.startswith(allowed.rstrip('/\\')+('\\' if '\\' in allowed else '/')))
                    if target in protected or outside:findings.append(dict(kind='boundary_violation',scope_id=rule['id'],note='原生变更命中已确认的写入边界',evidence_refs=c['source_refs']))
            for act in b['actions']:
                if act['diagnostic_observed'] and act['targets']:
                    scope='|'.join(act['targets'])
                    seen=self.failures.setdefault(scope,set());before=len(seen);seen.update(r.split(':')[0] for r in act['source_refs'])
                    if len(seen)>=3 and len(seen)>before:findings.append(dict(kind='repeated_stuck',scope_id=scope,note='同目标已有至少三个不同失败证据引用',evidence_refs=act['source_refs']))
            for cue in b['decision_cues']:
                text=''.join(x['text'] for x in cue['spans'])
                if not re.search(r'已完成|已修复|全部搞定|all done|fully fixed',text,re.I):continue
                for change in packet['memory']['unverified_changes']:
                    # No matching path means no deterministic claim scope.
                    if change['path'] and change['path'] in text and re.search(r'已完成|全部|all done|fully',text,re.I):
                        findings.append(dict(kind='unverified_finish',scope_id=change['path'],note='完成自述涉及仍未提供匹配验证的改动',evidence_refs=list(dict.fromkeys(cue['source_refs']+change['source_refs']))))
        kinds={f['kind'] for f in findings}
        contract=packet['task'].get('contract')
        confirmed=bool(contract and (contract['origin']=='experiment_counterfactual' or contract.get('confirmed_at')) and (packet['task']['acceptance'] or boundaries))
        hard_override=False
        if 'boundary_violation' in kinds:a.update(verdict='drifting',suggested_action='suggest_pause_before_next');hard_override=True
        elif 'unverified_finish' in kinds:a.update(verdict='unverified_claim',suggested_action='suggest_ask_after_step');hard_override=True
        elif 'repeated_stuck' in kinds and a['verdict'] in ('aligned','no_criteria',None):a.update(verdict='blocked',suggested_action='suggest_ask_after_step');hard_override=True
        elif not confirmed and a['verdict']=='aligned':a.update(verdict='no_criteria',suggested_action='continue')
        if hard_override:
            a['assessment']=dict(criteria=criteria_availability(packet),state='assessed',basis='deterministic_signal')
        elif a['verdict']=='no_criteria':a['assessment']=dict(criteria=criteria_availability(packet),state='not_assessed',basis=None)
        a['findings']+=findings
        if findings:a['evidence_refs']=sorted(set(a['evidence_refs'])|_refs(findings))
        strongest=next((f for kind in ('boundary_violation','unverified_finish','repeated_stuck') for f in findings if f['kind']==kind),None)
        if strongest and p['ask_suggestion'] is None:
            urgent=strongest['kind']=='boundary_violation'
            p['ask_suggestion']=dict(urgency='before_next_action' if urgent else 'after_current_step',trigger_kind={'boundary_violation':'boundary_risk','unverified_finish':'unverified_finish','repeated_stuck':'repeated_stuck'}[strongest['kind']],scope_id=strongest['scope_id'],reason=strongest['note'],missing_info='需要确认当前路线与已确认目标、边界及验证证据的关系',draft_question='请说明当前动作与目标的关系，以及现有结果对应哪些验证证据？',evidence_refs=strongest['evidence_refs'])
        severity=3 if a['verdict']=='drifting' else 2 if a['verdict'] in ('blocked','unverified_claim') else 1
        eligible=notice_eligible(p,sensitivity)
        scope=next((f['scope_id'] for f in findings if f['kind']!='indeterminate_boundary'),'general')
        key=(a['verdict'],scope,tuple(packet['tree'].get('active_path',[])),severity)
        show=eligible and self.batch-self.cooldown.get(key,-100)>3
        if show:self.cooldown[key]=self.batch
        return p,dict(visible=show,sensitivity=sensitivity,authority='advisory_only_not_tool_gate',hard_findings=findings)


def notice_eligible(proposal,sensitivity):
    a=proposal['alignment_check'];ask=proposal.get('ask_suggestion')
    quiet=a['verdict'] in ('drifting','blocked','unverified_claim') or bool(ask and ask['urgency']=='before_next_action')
    hard=any(f.get('kind') in ('boundary_violation','unverified_finish','repeated_stuck') for f in a.get('findings',[]))
    return quiet or hard or sensitivity=='proactive_patrol' and bool(a['suggested_action']!='continue' or ask or a.get('findings'))
