# -*- coding: utf-8 -*-
import argparse
import json
import sys
from pathlib import Path

from .store import build, Tape, encode, digest
from .driver import Driver


def emit(value):
    # ASCII JSON avoids Windows console encoding loss; payload strings decode unchanged.
    print(json.dumps(value, ensure_ascii=True, allow_nan=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description="Local raw-event recorder/replayer; no tool execution or model calls")
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="freeze, decode and index a source log into a NEW directory")
    imp.add_argument("source", type=Path)
    imp.add_argument("--output", type=Path, required=True)
    imp.add_argument("--checkpoint-every", type=int, default=200)
    inspect = sub.add_parser("inspect")
    inspect.add_argument("tape", type=Path)
    state = sub.add_parser("state")
    state.add_argument("tape", type=Path)
    cut = state.add_mutually_exclusive_group(required=True)
    cut.add_argument("--seq", type=int)
    cut.add_argument("--time-ms", type=float)
    play = sub.add_parser("play", help="emit prefix-safe raw-event envelopes as NDJSON to stdout")
    play.add_argument("tape", type=Path)
    play.add_argument("--mode", choices=("original", "compressed", "step"), default="original")
    play.add_argument("--speed", type=float, default=1)
    play.add_argument("--max-gap-ms", type=float, default=2000)
    play.add_argument("--through-seq", type=int)
    prefix = sub.add_parser("prefix", help="export original log prefix; not a resumable native session")
    prefix.add_argument("tape", type=Path)
    prefix.add_argument("--seq", type=int, required=True)
    prefix.add_argument("--output", type=Path, required=True)
    serve = sub.add_parser("serve", help="independent loopback replay viewer; starts paused")
    serve.add_argument("tape", type=Path)
    serve.add_argument("--port", type=int, default=8781)
    args = parser.parse_args()
    if args.command == "import":
        m = build(args.source, args.output, args.checkpoint_every)
        emit(dict(path=str(args.output.resolve()), status=m["status"], records=m["records"],
                  first_seq=m["first_seq"], last_seq=m["last_seq"], gaps=m["gaps"], api_calls=0))
        return 0
    if args.command == "serve":
        from .web import run_server
        run_server(args.tape, args.port)
        return 0
    with Tape(args.tape) as tape:
        if args.command == "inspect":
            emit(tape.manifest)
        elif args.command == "state":
            seq = tape.seq_at_time(args.time_ms) if args.time_ms is not None else args.seq
            value = tape.state_at(seq)
            emit(dict(through_seq=seq, state=value, state_hash=digest(value),
                      is_workspace_restore_point=False, context_complete=False))
        elif args.command == "play":
            driver = Driver(tape, args.mode, args.speed, args.max_gap_ms)
            driver.subscribe(emit)
            driver.run(args.through_seq)
        elif args.command == "prefix":
            tape.state_at(args.seq)  # Validate the cut before creating any file.
            args.output.mkdir(parents=True, exist_ok=False)
            (args.output / ".gitignore").write_text("*\n!.gitignore\n", encoding="utf-8")
            target = args.output / "prefix.jsonl"
            with target.open("xb") as dst:
                if tape.manifest.get("header") is not None:
                    # Original header bytes, not a re-serialization.
                    tape.raw.seek(0)
                    dst.write(tape.raw.readline())
                for seq in range(tape.first, args.seq + 1):
                    ref = tape.envelope(seq)["source_ref"]
                    tape.raw.seek(ref["offset"])
                    dst.write(tape.raw.read(ref["length"]))
            receipt = dict(dataset_id=tape.manifest["dataset_id"], through_seq=args.seq,
                           source_gaps=tape.manifest["gaps"], prior_state_unknown=tape.manifest["prior_state_unknown"],
                           context_complete=False, workspace_restored=False,
                           native_session_created=False, api_calls=0)
            (args.output / "receipt.json").write_text(encode(receipt) + "\n", encoding="utf-8")
            emit(dict(path=str(target.resolve()), **receipt))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except (ValueError, OSError, RuntimeError) as exc:
        print("dsh_replay: " + str(exc), file=sys.stderr)
        raise SystemExit(2)
