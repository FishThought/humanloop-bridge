"""Build a self-contained report from redacted frozen material. Zero API costs."""
import json
from pathlib import Path
from . import VERSION
from .dataset import file_hash, sha, wire, write_json, json_lines
from .replay import load_samples
from .batching import batches_for
from .baselines import projections
from .fixture_provider import response
from .tree_state import TreeState, PatchError


def protocol_selfcheck():
    state = TreeState("fixture")
    valid = response()
    first = state.apply(valid, "b1", "request1", ["fixture:E1"], ["fixture:E1"])
    second = state.apply(valid, "b1", "request1", ["fixture:E1"], ["fixture:E1"])
    before = wire(state.nodes)
    bad = response(batch="b2", request="request2", version=1, refs=["future:E99"])
    rejected = False
    try:
        state.apply(bad, "b2", "request2", ["fixture:E1"], ["fixture:E1"])
    except PatchError:
        rejected = True
    if not rejected or wire(state.nodes) != before:
        raise ValueError("protocol selfcheck failed")
    return dict(fixture_only=True, semantic_result=False, first_version=first["version"],
                duplicate_replayed=second["replayed"], future_rejected=rejected, atomic_unchanged=True)


def build_report(dataset, output):
    dataset, output = Path(dataset).resolve(), Path(output).resolve()
    if dataset == output or dataset in output.parents or output in dataset.parents:
        raise ValueError("report output must be separate from source dataset")
    samples = load_samples(dataset)
    output.mkdir(parents=True, exist_ok=False)
    (output / ".gitignore").write_text("*\n!.gitignore\n", encoding="utf-8")
    fingerprint = file_hash(dataset / "dataset_manifest.json")
    asset_hashes = {p.name: file_hash(p) for p in Path(__file__).parent.iterdir() if p.is_file()}
    identity = sha(wire(dict(dataset=fingerprint, assets=asset_hashes, step_cap=8)))
    experiment = dict(version="offline-report-v2", source_dataset_version=VERSION,
                      experiment_id="exp-" + identity[:16], source_manifest_sha256=fingerprint,
                      implementation_sha256=sha(wire(asset_hashes)), asset_hashes=asset_hashes,
                      source_dataset=str(dataset), api_calls=0, semantic_translation_executed=False,
                      status="building", privacy="local_only_best_effort_redaction_not_certified_for_external_sharing")
    write_json(output / "experiment_manifest.json", experiment)
    try:
        all_batches = []
        for s in samples:
            s["batches"] = batches_for(s)
            if not s["batches"]:
                raise ValueError("empty sample has no replay boundary")
            folder = output / "packets" / s["id"]
            folder.mkdir(parents=True)
            for batch in s["batches"]:
                c, d = batch.pop("c"), batch.pop("d")
                name = batch["id"].split(":")[-1]
                write_json(folder / (name + "-C.template.json"), c)
                write_json(folder / (name + "-D.template.json"), d)
                batch["reasoning"] = d["reasoning"]
                all_batches.append(dict(scope=s["id"], **{k: v for k, v in batch.items() if k != "reasoning"}))
            # Only sampled, redacted reasoning is embedded, once per batch. No full raw CoT in the page.
            for e in s["events"]:
                if "reason_full" in e:
                    e["reasoning_total_chars"] = len(e.pop("reason_full"))
        json_lines(output / "batches.jsonl", all_batches)
        computed = projections(samples)
        for view in ("A", "B"):
            write_json(output / (view + "-final-projection.json"), [dict(sample_id=p["id"], projection=p[view]) for p in computed])
        write_json(output / "prefix_metrics.json", [dict(id=p["id"], metrics=p["metrics"]) for p in computed])
        write_json(output / "protocol_fixture_check.json", protocol_selfcheck())
        public = dict(experiment_id=experiment["experiment_id"], version=experiment["version"], samples=samples)
        encoded = wire(public).decode("utf-8").replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
        assets = Path(__file__).parent
        template = (assets / "report.html").read_text("utf-8")
        # Replace source data last so event text containing a placeholder is not reinterpreted.
        replacements = {"__STYLE__": "report.css", "__CORE__": "core.js", "__APP__": "report_app.js"}
        for marker, filename in replacements.items():
            template = template.replace(marker, (assets / filename).read_text("utf-8"))
        html = template.replace("__DATA__", encoded).encode("utf-8")
        if len(html) > 8 * 1024 * 1024:
            raise ValueError("single-file report exceeds 8 MiB cap; reduce excerpts explicitly")
        (output / "report.html").write_bytes(html)
        experiment.update(status="complete", html_bytes=len(html), html_sha256=sha(html), samples=len(samples),
                          batches=len(all_batches), packet_too_large=sum(b["budget"]["status"] != "ready_template" for b in all_batches),
                          shared_cd_batches=True, source_redacted_only=True, expected_human_ratings="not_collected",
                          sample_summary=[dict(id=s["id"], category=s["category"], events=len(s["events"]), batches=len(s["batches"])) for s in samples])
        write_json(output / "experiment_manifest.json", experiment)
        (output / "RUNBOOK.md").write_text(
            "# 本地回放台\n\n双击 report.html 打开。所有脚本、样式和脱敏数据已内嵌，不需要启动服务。\n\n"
            "默认单步回放；A/B 只改变组织方式，证据相同。C/D 尚未运行，D 按钮只是开发用抽样预览。\n\n"
            "评测在当前批次锁定条件，失焦计时分账；导出 human_ratings.jsonl 后由人工独立评分。刷新可恢复草稿，浏览器禁用存储时仍可内存作答并下载。\n\n"
            "错误/歧义/采集缺口都只计算当前前缀。工具未报错不是验收通过，规则观察点不是自动裁判或断点。\n\n"
            "页面只内嵌有省略标记的脱敏摘录，不含 private 原文或实验密钥。规则脱敏不是外发保证，请勿直接分享整个研究目录。\n",
            encoding="utf-8")
        return experiment
    except BaseException as exc:
        experiment.update(status="failed", failure_class=type(exc).__name__)
        write_json(output / "experiment_manifest.json", experiment)
        raise
