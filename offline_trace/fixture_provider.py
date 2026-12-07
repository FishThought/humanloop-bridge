"""No network access: deterministic protocol-test responses, never semantic results."""
def response(scope="fixture", batch="b1", request="request1", version=0, refs=None):
    return dict(scope=scope, batch_id=batch, request_hash=request, base_version=version,
                analyzer_version="local-fixture-only", ops=[dict(op="upsert_cluster", id="cluster1",
                parent="goal", title="协议测试夹具，不是真实翻译", refs=refs or ["fixture:E1"])])
