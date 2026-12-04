"""Edge Monitor 聚合端（Aggregator）。

职责
----
1. 按 ``config.yaml`` 并发拉取所有节点的 ``/system/status``；
2. 把采样交给告警引擎判定，触发/恢复时推送到 IM 渠道；
3. 为前端提供一次请求拿到全量数据的 ``/api/status``。

设计取舍
--------
* PULL 架构：节点只需要暴露 HTTP 接口，不需要能访问聚合端，适合 NAT/内网穿透场景。
* 采样即判定：无论前端轮询还是后台巡检，都走同一个 ``collect``→``evaluate`` 流程，
  由引擎自身的连续次数与冷却窗口去重，避免重复通知。
* 后台巡检（``global.interval``）保证没人打开页面时告警依然生效。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware

from alerts import AlertEngine, AlertEvent, Rule, parse_rules
from config import ConfigLoader
from notifiers import build_notifiers, channel_summary, dispatch, format_event

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("edge.aggregator")

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.getenv("EDGE_CONFIG", BASE_DIR / "config.yaml"))
CONFIG_FALLBACK = BASE_DIR / "config.example.yaml"
MAX_CONCURRENCY = int(os.getenv("EDGE_CONCURRENCY", "16"))


class AppState:
    """把可变运行时状态收敛到一处，避免全局变量满天飞。"""

    def __init__(self) -> None:
        self.loader = ConfigLoader(CONFIG_PATH, fallback=CONFIG_FALLBACK, on_reload=self._on_reload)
        self.engine = AlertEngine([], cooldown=600)
        self.notifiers: list[Any] = []
        self.cfg: dict[str, Any] = {}
        self.notify_lock = asyncio.Lock()
        self.last_refresh: float = 0.0
        self.last_error: str | None = None

    def _on_reload(self, cfg: dict[str, Any]) -> None:
        alerts_cfg = cfg.get("alerts") or {}
        rules = parse_rules(alerts_cfg.get("rules"))
        self.engine = AlertEngine(rules, cooldown=float(alerts_cfg.get("cooldown", 600)))
        self.notifiers = build_notifiers(cfg.get("notifiers"))
        self.cfg = cfg
        logger.info(
            "配置就绪：%d 个节点 / %d 条规则 / %d 个通知渠道",
            len(cfg.get("nodes") or []),
            len(self.engine.rules),
            len(self.notifiers),
        )


state = AppState()


def _offline_sample(node: dict[str, Any], error: str) -> dict[str, Any]:
    return {
        "node_id": node["id"],
        "node_name": node.get("name", node["id"]),
        "status": "offline",
        "online": False,
        "error": error,
        "cpu": {"usage_percent": None, "cores": None, "load1": None},
        "memory": {"usage_percent": None, "total_gb": None, "available_gb": None},
        "disk": [],
        "system": {},
        "timestamp": None,
        "latency_ms": None,
    }


async def fetch_node(
    client: httpx.AsyncClient,
    node: dict[str, Any],
    cfg: dict[str, Any],
    semaphore: asyncio.Semaphore,
) -> dict[str, Any]:
    """拉取单个节点；任何异常都收敛成 offline 采样，保证并发 gather 不炸。"""

    global_cfg = cfg.get("global") or {}
    timeout = float(node.get("timeout") or global_cfg.get("timeout") or 5)
    token = node.get("token") or global_cfg.get("auth_token") or ""
    url = str(node["url"]).rstrip("/")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    started = time.perf_counter()

    async with semaphore:
        try:
            resp = await client.get(f"{url}/system/status", headers=headers, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - 网络错误统一降级
            logger.debug("节点 %s 拉取失败: %s", node["id"], exc)
            return _offline_sample(node, f"{type(exc).__name__}")
        latency = round((time.perf_counter() - started) * 1000, 1)

    if resp.status_code != 200:
        return _offline_sample(node, f"HTTP {resp.status_code}")

    try:
        payload = resp.json()
    except ValueError:
        return _offline_sample(node, "invalid JSON")

    payload.update(
        {
            "node_id": node["id"],
            "node_name": node.get("name", node["id"]),
            "status": "online",
            "online": True,
            "error": None,
            "latency_ms": latency,
        }
    )
    payload.setdefault("disk", [])
    payload.setdefault("system", {})
    return payload


async def collect(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = cfg.get("nodes") or []
    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
    async with httpx.AsyncClient() as client:
        return list(
            await asyncio.gather(*(fetch_node(client, n, cfg, semaphore) for n in nodes))
        )


async def evaluate_and_notify(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """跑一轮判定，触发的事件立即推送。返回本轮事件（dict 形式）。"""

    events: list[AlertEvent] = []
    for sample in samples:
        events.extend(
            state.engine.evaluate(sample["node_id"], sample.get("node_name", sample["node_id"]), sample)
        )
    if not events:
        return []
    async with state.notify_lock:
        for event in events:
            results = await dispatch(state.notifiers, event)
            status = "ok" if all(r["ok"] for r in results) and results else "skipped"
            if results and not all(r["ok"] for r in results):
                status = "partial"
            logger.info(
                "告警 %s %s/%s -> %s (%s)",
                event.kind,
                event.node_name,
                event.rule.id,
                status,
                ",".join(r["channel"] for r in results) or "无渠道",
            )
    return [event.as_dict() for event in events]


def _summary(samples: list[dict[str, Any]]) -> dict[str, Any]:
    online = sum(1 for s in samples if s.get("online"))
    return {
        "total": len(samples),
        "online": online,
        "offline": len(samples) - online,
        "updated_at": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
    }


async def refresh() -> dict[str, Any]:
    cfg = state.loader.load()
    samples = await collect(cfg)
    events = await evaluate_and_notify(samples)
    state.last_refresh = time.time()
    alerts_cfg = cfg.get("alerts") or {}
    return {
        "summary": _summary(samples),
        "nodes": samples,
        "alerts": state.engine.active(),
        "events": events,
        "notifiers": channel_summary(cfg.get("notifiers")),
        "alerts_enabled": bool(alerts_cfg.get("enabled", True)),
    }


async def poll_loop() -> None:
    while True:
        try:
            cfg = state.loader.load()
            interval = max(5, int(cfg.get("global", {}).get("interval", 60)))
            await refresh()
            state.last_error = None
        except asyncio.CancelledError:  # pragma: no cover
            raise
        except Exception as exc:  # noqa: BLE001
            state.last_error = str(exc)
            logger.exception("后台巡检失败: %s", exc)
            interval = 30
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
    state.loader.load()
    task = asyncio.create_task(poll_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:  # pragma: no cover
            pass


app = FastAPI(title="Edge Monitor Aggregator", version="2.0.0", lifespan=lifespan)

_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
if _origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    return {"status": "ok", "last_refresh": state.last_refresh, "error": state.last_error}


@app.get("/api/status")
async def api_status() -> dict[str, Any]:
    """一次请求拿到全量数据（前端只轮询这一个接口）。"""

    return await refresh()


@app.get("/api/nodes")
async def api_nodes() -> list[dict[str, Any]]:
    """兼容旧前端：仅返回节点清单。"""

    cfg = state.loader.load()
    return [{"id": n["id"], "name": n.get("name", n["id"])} for n in cfg.get("nodes") or []]


@app.get("/api/node/{node_id}/status")
async def api_node_status(node_id: str) -> dict[str, Any]:
    """兼容旧前端：单节点实时状态。"""

    cfg = state.loader.load()
    node = next((n for n in cfg.get("nodes") or [] if n["id"] == node_id), None)
    if node is None:
        raise HTTPException(status_code=404, detail="node not found")
    semaphore = asyncio.Semaphore(1)
    async with httpx.AsyncClient() as client:
        return await fetch_node(client, node, cfg, semaphore)


@app.get("/api/alerts")
async def api_alerts() -> dict[str, Any]:
    return {"alerts": state.engine.active(), "rules": [r.__dict__ for r in state.engine.rules]}


@app.post("/api/alerts/test")
async def api_alert_test(request: Request) -> dict[str, Any]:
    """发送一条测试告警，用来确认 IM 机器人配置是否正确。"""

    body: dict[str, Any] = {}
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - 允许空 body
        pass
    channel = (body or {}).get("channel")
    notifiers = state.notifiers
    if channel:
        notifiers = [n for n in notifiers if n.name == channel]
        if not notifiers:
            raise HTTPException(status_code=400, detail=f"channel {channel} not enabled")

    rule = Rule(id="test", name="通知渠道连通性测试", metric="online", op="==", threshold=True)
    event = AlertEvent("firing", "test-node", "Edge Monitor", rule, True)
    title, markdown = format_event(event)
    markdown += "\n\n> 收到这条消息说明 Webhook 配置正确。"
    sent = await asyncio.gather(*(n.send(title, markdown) for n in notifiers))
    results = [
        {"channel": n.name, "ok": ok, "detail": detail} for n, (ok, detail) in zip(notifiers, sent)
    ]
    return {"sent": len(results), "results": results}
