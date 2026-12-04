"""通知渠道：Telegram / 企业微信 / 钉钉 / Server酱 / 通用 Webhook。

所有渠道都是「Webhook 推送」这一类，因此实现成一个统一的 ``Notifier``：
构造时按配置生成 URL 与 payload，发送时统一走 httpx。

安全与可靠性
------------
* 密钥只从环境变量注入（配置文件里写 ``${VAR}`` 占位符），不入库。
* 失败不抛出，返回 ``(ok, detail)``，避免一个渠道挂掉影响其它渠道。
* 钉钉支持「加签」模式（HMAC-SHA256），``signed_url`` 是纯函数，便于单测。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import logging
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

logger = logging.getLogger(__name__)

HTTP_TIMEOUT = 8.0
WECOM_MARK_LIMIT = 4096
SEVERITY_ICON = {"info": "🔵", "warning": "🟠", "critical": "🔴"}


@dataclass
class Notifier:
    name: str
    kind: str
    config: dict[str, Any]

    async def send(self, title: str, markdown: str) -> tuple[bool, str]:
        try:
            return await self._send(title, markdown)
        except Exception as exc:  # pragma: no cover - 网络异常路径
            logger.warning("通知渠道 %s 发送失败: %s", self.name, exc)
            return False, f"{type(exc).__name__}: {exc}"

    async def _send(self, title: str, markdown: str) -> tuple[bool, str]:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
            if self.kind == "telegram":
                url = f"https://api.telegram.org/bot{self.config['bot_token']}/sendMessage"
                payload = {
                    "chat_id": self.config["chat_id"],
                    "text": _to_telegram_html(title, markdown),
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                }
                resp = await client.post(url, json=payload)
            elif self.kind == "wecom":
                url = self.config["webhook"]
                payload = {
                    "msgtype": "markdown",
                    "markdown": {"content": _truncate(markdown, WECOM_MARK_LIMIT)},
                }
                resp = await client.post(url, json=payload)
            elif self.kind == "dingtalk":
                url = signed_url(self.config["webhook"], self.config.get("secret", ""))
                payload = {
                    "msgtype": "markdown",
                    "markdown": {"title": title, "text": markdown},
                }
                resp = await client.post(url, json=payload)
            elif self.kind == "serverchan":
                url = f"https://sctapi.ftqq.com/{self.config['sendkey']}.send"
                resp = await client.post(url, data={"title": title, "desp": markdown})
            elif self.kind == "webhook":
                payload = {"title": title, "text": markdown}
                headers = {}
                if self.config.get("token"):
                    headers["Authorization"] = f"Bearer {self.config['token']}"
                resp = await client.post(self.config["url"], json=payload, headers=headers)
            else:  # pragma: no cover
                return False, f"未知渠道类型: {self.kind}"

        ok = resp.status_code < 300
        if ok and self.kind in {"wecom", "dingtalk"}:
            body = resp.json() if resp.content else {}
            if body.get("errcode") not in (None, 0):
                return False, f"errcode={body.get('errcode')} {body.get('errmsg', '')}"
        if ok and self.kind == "telegram":
            body = resp.json() if resp.content else {}
            if not body.get("ok", True):
                return False, str(body.get("description", "telegram error"))
        if ok and self.kind == "serverchan":
            body = resp.json() if resp.content else {}
            if body.get("code") not in (None, 0):
                return False, f"code={body.get('code')} {body.get('message', '')}"
        if not ok:
            return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
        return True, "ok"


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 20] + "\n...(已截断)"


def _to_telegram_html(title: str, markdown: str) -> str:
    """Telegram 用 HTML 模式更稳：只做最小转义，保留换行。"""

    body = html.escape(markdown, quote=False)
    return f"<b>{html.escape(title, quote=False)}</b>\n{body}"


def signed_url(webhook: str, secret: str, timestamp_ms: int | None = None) -> str:
    """钉钉加签算法：``timestamp\\nsecret`` 做 HMAC-SHA256 再 base64 + urlencode。"""

    if not secret:
        return webhook
    ts = str(timestamp_ms if timestamp_ms is not None else int(time.time() * 1000))
    digest = hmac.new(
        secret.encode("utf-8"), f"{ts}\n{secret}".encode("utf-8"), hashlib.sha256
    ).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(digest))
    sep = "&" if "?" in webhook else "?"
    return f"{webhook}{sep}timestamp={ts}&sign={sign}"


def build_notifiers(cfg: dict[str, Any] | None) -> list[Notifier]:
    """按配置构建已启用的渠道列表。"""

    cfg = cfg or {}
    notifiers: list[Notifier] = []
    for kind in ("telegram", "wecom", "dingtalk", "serverchan", "webhook"):
        item = cfg.get(kind) or {}
        if not item.get("enabled"):
            continue
        required = {
            "telegram": ("bot_token", "chat_id"),
            "wecom": ("webhook",),
            "dingtalk": ("webhook",),
            "serverchan": ("sendkey",),
            "webhook": ("url",),
        }[kind]
        missing = [key for key in required if not item.get(key)]
        if missing:
            logger.warning("渠道 %s 缺少配置项 %s，已跳过", kind, ", ".join(missing))
            continue
        notifiers.append(Notifier(name=kind, kind=kind, config=dict(item)))
    return notifiers


def channel_summary(cfg: dict[str, Any] | None) -> list[dict[str, Any]]:
    """返回渠道启用状态，供 /api/status 展示。"""

    cfg = cfg or {}
    out = []
    for kind in ("telegram", "wecom", "dingtalk", "serverchan", "webhook"):
        item = cfg.get(kind) or {}
        out.append({"name": kind, "enabled": bool(item.get("enabled"))})
    return out


def format_event(event: Any) -> tuple[str, str]:
    """把 AlertEvent 渲染成 (标题, Markdown 正文)。"""

    icon = SEVERITY_ICON.get(event.rule.severity, "⚪")
    is_firing = event.kind == "firing"
    action = "触发" if is_firing else "恢复"
    title = f"{icon} [{action}] {event.rule.name} · {event.node_name}"
    local_time = datetime.fromtimestamp(event.at).strftime("%Y-%m-%d %H:%M:%S")
    value = event.value
    if isinstance(value, bool):
        value_text = "在线" if value else "离线"
    elif isinstance(value, (int, float)):
        value_text = f"{value}%"
    else:
        value_text = str(value)

    if event.rule.metric == "online":
        target = f"可达性 = {value_text}"
    else:
        target = f"{event.rule.metric} = {value_text}（阈值 {event.rule.op} {event.rule.threshold}）"

    lines = [
        f"### {icon} [{action}] {event.rule.name}",
        "",
        f"- **节点**：{event.node_name}（`{event.node_id}`）",
        f"- **指标**：{target}",
        f"- **级别**：{event.rule.severity}",
        f"- **时间**：{local_time}",
    ]
    return title, "\n".join(lines)


async def dispatch(notifiers: list[Notifier], event: Any) -> list[dict[str, Any]]:
    """向所有渠道并发推送，返回每个渠道的结果。"""

    if not notifiers:
        return []
    title, markdown = format_event(event)
    results = await _gather(notifiers, title, markdown)
    for result in results:
        if not result["ok"]:
            logger.warning("通知渠道 %s 失败: %s", result["channel"], result["detail"])
    return results


async def _gather(notifiers: list[Notifier], title: str, markdown: str) -> list[dict[str, Any]]:
    import asyncio

    async def one(notifier: Notifier) -> dict[str, Any]:
        ok, detail = await notifier.send(title, markdown)
        return {"channel": notifier.name, "ok": ok, "detail": detail}

    return list(await asyncio.gather(*(one(n) for n in notifiers)))
