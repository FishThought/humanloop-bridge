# coding: utf-8
"""Field-scoped detection only; original text and evidence are never rewritten."""
import re

RULES=[('bare_command',re.compile(r'(?:^|\s)(?:pwsh|powershell|curl|wget|bash|cmd)(?:\.exe)?\s+(?:-[\w-]+|https?://)',re.I)),
       ('log_key',re.compile(r'\b(?:STATUS|EXIT|exit_code)\s*[=:]\s*-?\d+\b',re.I)),
       ('traceback',re.compile(r'Traceback\s*(?:\(most recent call last\)|:)',re.I))]


def inspect_text(value,field):
    if not isinstance(value,str):return []
    return [dict(field=field,rule_id=name,start=m.start(),end=m.end(),matched=m.group(0),severity='presentation_warning_not_fact_error') for name,pattern in RULES for m in pattern.finditer(value)]


def inspect_tree(tree):
    result=inspect_text(tree.get('now_caption',''),'now_caption')
    for n in tree.get('nodes',[]):
        for field in ('title','outcome_line'):result+=inspect_text(n.get(field,''),'nodes.%s.%s'%(n['id'],field))
    return result
