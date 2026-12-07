import argparse
import json
from pathlib import Path

from .dataset import build_dataset, verify_dataset, write_json


def main():
    parser = argparse.ArgumentParser(description="Local-only frozen dsh dataset builder; no API calls")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build")
    build.add_argument("--spec", type=Path, required=True)
    build.add_argument("--output", type=Path, required=True)
    verify = sub.add_parser("verify")
    verify.add_argument("dataset", type=Path)
    fixture = sub.add_parser("fixtures")
    fixture.add_argument("directory", type=Path)
    report = sub.add_parser("report")
    report.add_argument("--dataset", type=Path, required=True)
    report.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "build":
        specs = json.loads(args.spec.read_text("utf-8"))
        result = build_dataset(specs["samples"], args.output)
        print(json.dumps(dict(path=str(args.output.resolve()), status=result["status"], api_calls=0,
                              samples=[{k: s[k] for k in ("id", "split", "model_steps", "selected_records", "normalized_events", "counted_calls")} for s in result["samples"]]), ensure_ascii=True))
    elif args.command == "verify":
        result = verify_dataset(args.dataset)
        print(json.dumps(result))
        return 0 if result["ok"] else 1
    elif args.command == "report":
        from .render import build_report
        result = build_report(args.dataset, args.output)
        print(json.dumps(dict(path=str((args.output / "report.html").resolve()), status=result["status"],
                              html_bytes=result["html_bytes"], samples=result["samples"], batches=result["batches"],
                              packet_too_large=result["packet_too_large"], api_calls=0)))
    else:
        from .fixtures import write_fixtures
        paths = write_fixtures(args.directory)
        print(json.dumps({k: str(p.resolve()) for k, p in paths.items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
