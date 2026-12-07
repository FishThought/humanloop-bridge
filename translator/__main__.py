import argparse,json,sys
from pathlib import Path
from .runner import preflight,evaluate
from .client import BridgeClient


def main():
    p=argparse.ArgumentParser(description='Read-only native intent translator v1.2; never controls source tools')
    sub=p.add_subparsers(dest='command')
    reader=sub.add_parser('read',help='Read accepted trace snapshots without any model or host connection')
    reader.add_argument('--tape',type=Path,required=True);reader.add_argument('--trace',type=Path,required=True);reader.add_argument('--output',type=Path,required=True)
    for name in ('preflight','evaluate','observe'):
        x=sub.add_parser(name);x.add_argument('--tape',type=Path,required=True);x.add_argument('--output',type=Path,required=True)
        x.add_argument('--first',type=int,default=2405);x.add_argument('--last',type=int,default=3702)
        if name in ('evaluate','observe'):
            x.add_argument('--protocol',choices=['imperative','declarative'],default='imperative');x.add_argument('--few-shot',action='store_true')
            x.add_argument('--descriptor',type=Path,default=Path('work/translator-lab/bridge.json'));x.add_argument('--host-session-id',required=True)
            x.add_argument('--baseline',type=Path,required=True);x.add_argument('--contract-b',type=Path,required=name=='evaluate')
            if name=='observe':x.add_argument('--reasoning-mode',choices=['follow_host','lowest_supported'],default='lowest_supported')
    a=p.parse_args()
    if a.command=='read':
        from .recorded import open_recorded
        from .observer import Observer
        run=open_recorded(a.tape,a.trace,a.output)
        ui=Observer(run,a.output);print(ui.url,flush=True);ui.serve();return 0
    elif a.command=='preflight':result=preflight(a.tape,a.output,a.first,a.last)
    elif a.command=='evaluate':result=evaluate(a.tape,a.output,a.first,a.last,BridgeClient(a.descriptor,a.protocol,a.few_shot),a.host_session_id,json.loads(a.baseline.read_text(encoding='utf-8')),json.loads(a.contract_b.read_text(encoding='utf-8')),a.protocol,a.few_shot)
    elif a.command=='observe':
        from dsh_replay.store import Tape
        from .prefix import PrefixSource
        from .runner import TranslationRun
        from .observer import Observer
        client=BridgeClient(a.descriptor,a.protocol,a.few_shot);selection=client.selection(a.host_session_id)
        baseline=json.loads(a.baseline.read_text(encoding='utf-8'))
        with Tape(a.tape) as tape:
            if baseline['source_sha256']!=tape.manifest['decoded_sha256']:raise ValueError('baseline_mismatch')
            source=PrefixSource([tape.envelope(i) for i in range(tape.first,a.last+1)])
        contract=json.loads(a.contract_b.read_text(encoding='utf-8')) if a.contract_b else None
        run=TranslationRun(source,client,selection,first=a.first,last=a.last,mode=a.reasoning_mode,contract=contract,protocol=a.protocol,few_shot=a.few_shot)
        a.output.mkdir(parents=True,exist_ok=False);(a.output/'.gitignore').write_text('*\n',encoding='utf-8');(a.output/'redaction.key').write_bytes(source.options['redaction_key'])
        ui=Observer(run,a.output);print(ui.url,flush=True);ui.serve();return 0
    else:p.print_help();return 0
    print(json.dumps(result,ensure_ascii=False));return 0


if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,OSError) as e:print('translator: '+str(e),file=sys.stderr);raise SystemExit(2)
