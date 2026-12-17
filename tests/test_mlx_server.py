import json

from video_agent import llm, mlx_server


def _folder(root, name, cfg):
    p = root / name
    p.mkdir(parents=True)
    (p / "config.json").write_text(json.dumps(cfg))
    (p / "model.safetensors").write_bytes(b"x" * 10)
    return p


def test_lists_only_mlx_folders(tmp_path, monkeypatch):
    _folder(tmp_path, "pub/Inkling-MLX-4bit", {"quantization": {"bits": 4}, "vision_config": {}})
    _folder(tmp_path, "pub/plain-gguf", {"model_type": "x"})  # no quantization, no MLX name
    monkeypatch.setattr(mlx_server, "_dirs", lambda: [tmp_path])
    rows = mlx_server.models()
    assert [r["key"] for r in rows] == ["mlx:pub/Inkling-MLX-4bit"]
    assert rows[0]["vision"] is True and rows[0]["size"] == 10
    assert mlx_server.server_model("mlx:pub/Inkling-MLX-4bit") == str(
        tmp_path / "pub/Inkling-MLX-4bit"
    )


def test_llm_dispatches_mlx_models(monkeypatch):
    calls = []
    monkeypatch.setattr(mlx_server, "loaded", lambda m: calls.append(("loaded", m)) or None)
    monkeypatch.setattr(
        mlx_server, "load", lambda m, c=0, ttl_s=None: calls.append(("load", m, ttl_s))
    )
    monkeypatch.setattr(mlx_server, "unload", lambda m=None: calls.append(("unload", m)))
    monkeypatch.setattr(llm, "_lms", lambda *a: (_ for _ in ()).throw(AssertionError("lms used")))
    assert llm.loaded("mlx:a/b") is None
    llm.load("mlx:a/b", 4096, 300)
    llm.unload("mlx:a/b")
    assert calls == [("loaded", "mlx:a/b"), ("load", "mlx:a/b", 300), ("unload", "mlx:a/b")]


def test_unload_never_touches_foreign_process(tmp_path, monkeypatch):
    monkeypatch.setattr(mlx_server, "_home", lambda: tmp_path)  # no pid file: nothing to stop
    killed = []
    monkeypatch.setattr(mlx_server.os, "killpg", lambda *a: killed.append(a))
    mlx_server.unload()
    assert killed == []


def test_backend_routes_mlx_model_to_mlx_server(monkeypatch, tmp_path):
    from video_agent.backends import LMStudioBackend

    monkeypatch.setattr(mlx_server, "path", lambda m: tmp_path / "folder")
    monkeypatch.setattr(mlx_server, "supports_vision", lambda m: True)
    monkeypatch.setattr(mlx_server, "url", lambda: "http://127.0.0.1:8091")
    b = LMStudioBackend("http://127.0.0.1:1234", "mlx:pub/m", 4096, lambda: None)
    assert b.base_url == "http://127.0.0.1:8091"
    body = b._body([{"role": "user", "content": "hi"}], None, None)
    assert body["model"] == str(tmp_path / "folder") and body["max_tokens"] == 32768
    b.model = "qwen"
    assert b.base_url == "http://127.0.0.1:1234"


def test_reap_idle_respects_ttl_and_in_flight(tmp_path, monkeypatch):
    monkeypatch.setattr(mlx_server, "_home", lambda: tmp_path)
    (tmp_path / "state.json").write_text(json.dumps({"model": "mlx:a/b", "ttl_s": 300}))
    monkeypatch.setattr(mlx_server, "_pid", lambda: 123)
    stopped = []
    monkeypatch.setattr(mlx_server, "unload", lambda m=None: stopped.append(1))
    act = {"in_flight": 0, "last_request_at": 1000.0}
    monkeypatch.setattr(mlx_server, "activity", lambda: act)
    assert not mlx_server.reap_idle(now=1200.0) and not stopped  # idle 200 s < ttl
    act["in_flight"] = 1
    assert not mlx_server.reap_idle(now=2000.0) and not stopped  # a request is running
    act["in_flight"] = 0
    assert mlx_server.reap_idle(now=2000.0) and stopped == [1]


def test_footprint_prefers_measured_peak(tmp_path, monkeypatch):
    monkeypatch.setattr(mlx_server, "_home", lambda: tmp_path)
    monkeypatch.setattr(mlx_server, "models", lambda: [{"key": "mlx:a/b", "size": 16 * 2**30}])
    monkeypatch.setattr(mlx_server, "_settings", lambda: type("S", (), {"mlx_apc_memory_gb": 8})())
    assert mlx_server.footprint_gib("mlx:a/b", 1.25) == 28.0  # 16 x 1.25 + 8 (estimate)
    (tmp_path / "peaks.json").write_text(json.dumps({"mlx:a/b": 40.66}))
    assert mlx_server.footprint_gib("mlx:a/b", 1.25) == 37.9  # measured 40.66 GB
