"""Reuse the existing HMAC redactor without its quadratic known-value loop."""
import re
import json

COOKIE_KEY = re.compile(r'(?i)^(?:csrftoken|csrf_token|xsrf_token|x-csrftoken|x-xsrf-token|sessionid|jsessionid|phpsessid|auth_token)$')
COOKIE_VALUE = re.compile(r'''(?ix)(\b(?:csrftoken|csrf_token|xsrf_token|x-csrftoken|x-xsrf-token|sessionid|jsessionid|phpsessid|auth_token)\b["']?\s*[:=]\s*)(?:"([^"\r\n]*)"|'([^'\r\n]*)'|([^;\s,&}\r\n]+))''')


def cookie_redact(redactor,value):
    def token(label,secret):
        if not secret or re.fullmatch(r'\[[A-Z_]+#[0-9a-f]{16}\]',secret):return secret
        return redactor.token(label,secret)
    if isinstance(value,dict):
        return {k:token(k,v) if COOKIE_KEY.fullmatch(k) and isinstance(v,str) else cookie_redact(redactor,v) for k,v in value.items()}
    if isinstance(value,list):return [cookie_redact(redactor,v) for v in value]
    if not isinstance(value,str):return value
    try:parsed=json.loads(value)
    except (ValueError,TypeError):parsed=None
    if isinstance(parsed,(dict,list)):return json.dumps(cookie_redact(redactor,parsed),ensure_ascii=False)
    def replace(m):
        label=re.match(r'[\w-]+',m[1])[0]
        secret=next(s for s in m.groups()[1:] if s is not None)
        marker=token(label,secret)
        return m[1]+'"'+marker+'"'
    return COOKIE_VALUE.sub(replace,value)


def discover(redactor,value):
    cookie_redact(redactor,value)
    redactor.redact(value)
    def visit(v):
        if isinstance(v,dict):
            for x in v.values():visit(x)
        elif isinstance(v,list):
            for x in v:visit(x)
        elif isinstance(v,str):
            for m in re.finditer(r'https?://([^/@\s]+:[^/@\s]+)@',v):
                secret=m[1];redactor.known[secret]=redactor.token('url_credentials',secret)
    visit(value)


def redact_export(redactor,value):
    candidate=redactor.redact(cookie_redact(redactor,value))
    signature=tuple(redactor.known.items())
    if getattr(redactor,'_replacement_signature',None)!=signature:
        redactor._replacement_signature=signature
        redactor._replacement_pattern=re.compile('|'.join(re.escape(k) for k in sorted(redactor.known,key=len,reverse=True))) if redactor.known else None
    pattern=redactor._replacement_pattern
    def replace(v):
        if isinstance(v,dict):return {k:replace(x) for k,x in v.items()}
        if isinstance(v,list):return [replace(x) for x in v]
        return pattern.sub(lambda m:redactor.known[m[0]],v) if isinstance(v,str) and pattern else v
    return replace(candidate)
