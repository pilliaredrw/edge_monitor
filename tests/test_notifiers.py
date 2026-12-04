"""通知渠道单元测试：钉钉加签、渠道构建、消息渲染。"""

import base64
import hashlib
import hmac
import urllib.parse

import pytest

from alerts import AlertEvent, Rule
from notifiers import build_notifiers, channel_summary, format_event, signed_url


def test_dingtalk_signature_known_value():
    secret = "SECtest-secret"
    ts = 1700000000000
    digest = hmac.new(secret.encode(), f"{ts}\n{secret}".encode(), hashlib.sha256).digest()
    expected = urllib.parse.quote_plus(base64.b64encode(digest))
    url = signed_url("https://oapi.dingtalk.com/robot/send?access_token=abc", secret, ts)
    assert url.endswith(f"timestamp={ts}&sign={expected}")
    assert "&sign=" in url  # webhook 已有 query，必须用 & 拼接


def test_signed_url_without_secret_is_unchanged():
    url = "https://example.com/hook"
    assert signed_url(url, "") == url


def test_build_notifiers_requires_config():
    cfg = {
        "telegram": {"enabled": True},  # 缺 bot_token/chat_id
        "wecom": {"enabled": True, "webhook": "https://qyapi.weixin.qq.com/x"},
        "dingtalk": {"enabled": False, "webhook": "https://x"},
        "serverchan": {"enabled": True, "sendkey": "SCTkey"},
        "webhook": {"enabled": True, "url": "https://example.com/hook"},
    }
    names = [n.name for n in build_notifiers(cfg)]
    assert names == ["wecom", "serverchan", "webhook"]


def test_channel_summary_flags():
    summary = channel_summary({"telegram": {"enabled": True}, "wecom": {}})
    assert {"name": "telegram", "enabled": True} in summary
    assert {"name": "wecom", "enabled": False} in summary
    assert len(summary) == 5


def test_format_event_firing_and_resolved():
    rule = Rule(id="cpu_high", name="CPU 使用率过高", metric="cpu.usage_percent", op=">", threshold=85, severity="warning")
    firing = AlertEvent("firing", "us-la-01", "LA 云主机", rule, 93.2, at=1700000000)
    title, body = format_event(firing)
    assert "触发" in title and "LA 云主机" in title
    assert "cpu.usage_percent = 93.2%" in body
    assert "阈值 > 85" in body
    assert "us-la-01" in body

    resolved = AlertEvent("resolved", "us-la-01", "LA 云主机", rule, 20.0, at=1700000000)
    title, body = format_event(resolved)
    assert "恢复" in title
    assert "20.0%" in body


def test_format_event_offline_boolean():
    rule = Rule(id="node_offline", name="节点离线", metric="online", op="==", threshold=False, severity="critical")
    title, body = format_event(AlertEvent("firing", "n1", "节点1", rule, False, at=1700000000))
    assert "离线" in body
    assert "可达性" in body


@pytest.mark.asyncio
async def test_dispatch_no_notifiers_returns_empty():
    from notifiers import dispatch

    assert await dispatch([], AlertEvent("firing", "n", "n", Rule(id="r", name="r", metric="online"), True)) == []
