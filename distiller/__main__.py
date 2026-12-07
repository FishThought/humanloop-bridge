"""Standalone distillation CLI, without production or model dependencies."""
import argparse
import json
from pathlib import Path
import sys
import secrets

from dsh_replay.store import Tape
from dsh_replay.driver import Driver
from .adapter import ReplayConsumer
from .packet import build_input
from .signals import wire, digest


def main():
    parser = argparse.ArgumentParser(description="Deterministic static facts from complete replay events; zero model calls")
    sub = parser.add_subparsers(dest="command")
    build = sub.add_parser("build", help="write static facts and nine-section translator preflight to a NEW directory")
    build.add_argument("tape", type=Path)
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--through-seq", type=int)
    build.add_argument("--after-seq", type=int)
    build.add_argument("--packet-bytes", type=int, default=12288)
    build.add_argument("--redaction-key", type=Path)
    batches = sub.add_parser("batches", help="automatically split contiguous prefixes into HMAC-redacted packets")
    batches.add_argument("tape", type=Path)
    batches.add_argument("--output", type=Path, required=True)
    batches.add_argument("--through-seq", type=int)
    batches.add_argument("--packet-bytes", type=int, default=12288)
    batches.add_argument("--redaction-key", type=Path)
    serve = sub.add_parser("serve", help="independent three-column review; starts paused")
    serve.add_argument("tape", type=Path)
    serve.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "serve":
        from .web import run_server
        run_server(args.tape, args.port)
        return 0
    with Tape(args.tape) as tape:
        end = tape.last if args.through_seq is None else args.through_seq
        if not tape.first - 1 <= end <= tape.last:
            raise ValueError("cutoff outside tape")
        driver = Driver(tape, "step")
        key = args.redaction_key.read_bytes() if args.redaction_key else secrets.token_bytes(32)
        if len(key) != 32:raise ValueError("redaction key must contain exactly 32 bytes")
        if args.command == "batches":
            from .batching import PacketBatcher
            batcher=PacketBatcher(driver.context(),max_bytes=args.packet_bytes,redaction_key=key)
            args.output.mkdir(parents=True,exist_ok=False)
            (args.output/".gitignore").write_text("*\n!.gitignore\n",encoding="utf-8")
            (args.output/"redaction.key").write_bytes(key)
            with (args.output/"translator-batches.jsonl").open("w",encoding="utf-8") as dst:
                def accept(event):
                    for job in batcher.ingest(event):dst.write(wire(job)+"\n")
                driver.subscribe(accept)
                driver.run(end)
                for job in batcher.finish():dst.write(wire(job)+"\n")
            report=dict(through_seq=end,batches=len(batcher.emitted),max_input_bytes=max((b['input_bytes'] for b in batcher.emitted),default=0),
                        contiguous=True,model_calls=0,privacy="hmac_redacted_patterns_not_guaranteed_complete")
            (args.output/"receipt.json").write_text(wire(report)+"\n",encoding="utf-8")
            print(json.dumps(report))
            return 0
        consumer = ReplayConsumer(driver,redaction_key=key)
        driver.run(end)
        engine = consumer.engine
        # No artificial EOS seal: the build must equal an online prefix at this cut.
        facts = engine.snapshot()
        packet, budget = build_input(engine, args.after_seq, max_bytes=args.packet_bytes)
        args.output.mkdir(parents=True, exist_ok=False)
        (args.output / ".gitignore").write_text("*\n!.gitignore\n", encoding="utf-8")
        (args.output / "redaction.key").write_bytes(key)
        for name, value in (("facts.json", facts), ("translator-input.json", packet), ("budget.json", budget)):
            (args.output / name).write_text(wire(value) + "\n", encoding="utf-8")
        resolver={k:dict(seq=v['seq'],source_ref=v['source_ref'],fields=[dict(ref=f['ref'],field=f['field']) for f in v['fields']]) for k,v in engine.evidence.items()}
        (args.output/'evidence-index.json').write_text(wire(resolver)+'\n',encoding='utf-8')
        receipt = dict(output=str(args.output.resolve()), through_seq=end, statistics=facts["statistics"], facts_sha256=digest(facts),
                       budget=budget, privacy="facts_local_raw; translator_input_hmac_redacted_patterns_not_guaranteed_complete", source_dataset=tape.manifest["dataset_id"])
        (args.output / "receipt.json").write_text(wire(receipt) + "\n", encoding="utf-8")
        print(json.dumps(receipt, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, RuntimeError) as exc:
        print("distiller: " + str(exc), file=sys.stderr)
        raise SystemExit(2)
