"""配置模块单元测试：环境变量展开、默认值、热重载。"""

import os
import time

from config import ConfigLoader, expand_env, normalise


def test_expand_env(monkeypatch):
    monkeypatch.setenv("AGENT_TOKEN", "s3cret")
    monkeypatch.setenv("TG_CHAT_ID", "123")
    cfg = {"global": {"auth_token": "${AGENT_TOKEN}"}, "notifiers": {"telegram": {"chat_id": "${TG_CHAT_ID}"}}}
    result = expand_env(cfg)
    assert result["global"]["auth_token"] == "s3cret"
    assert result["notifiers"]["telegram"]["chat_id"] == "123"


def test_expand_env_missing_becomes_empty(monkeypatch):
    monkeypatch.delenv("MISSING_VAR", raising=False)
    assert expand_env("${MISSING_VAR}") == ""
    assert expand_env(42) == 42
    assert expand_env(["${MISSING_VAR}", "x"]) == ["", "x"]


def test_normalise_defaults():
    cfg = normalise({"nodes": [{"id": "a"}]})
    assert cfg["global"]["timeout"] == 5.0
    assert cfg["global"]["interval"] == 60
    assert cfg["alerts"] == {}
    assert cfg["notifiers"] == {}


def test_loader_hot_reload(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOKEN", "tok")
    path = tmp_path / "config.yaml"
    path.write_text(
        "global:\n  auth_token: ${AGENT_TOKEN}\nnodes:\n  - id: a\n    url: http://127.0.0.1:8000\n",
        encoding="utf-8",
    )
    loaded = []
    loader = ConfigLoader(path, on_reload=loaded.append)
    cfg = loader.load()
    assert cfg["global"]["auth_token"] == "tok"
    assert [n["id"] for n in cfg["nodes"]] == ["a"]
    assert len(loaded) == 1

    # 相同 mtime 不重复加载
    assert loader.load() is cfg
    assert len(loaded) == 1

    path.write_text(
        "global:\n  auth_token: ${AGENT_TOKEN}\nnodes:\n  - id: b\n    url: http://127.0.0.1:8001\n",
        encoding="utf-8",
    )
    os.utime(path, (time.time() + 5, time.time() + 5))
    cfg2 = loader.load()
    assert [n["id"] for n in cfg2["nodes"]] == ["b"]
    assert len(loaded) == 2


def test_loader_fallback(tmp_path):
    missing = tmp_path / "config.yaml"
    fallback = tmp_path / "config.example.yaml"
    fallback.write_text("nodes:\n  - id: demo\n    url: http://127.0.0.1:8000\n", encoding="utf-8")
    loader = ConfigLoader(missing, fallback=fallback)
    assert loader.load()["nodes"][0]["id"] == "demo"
