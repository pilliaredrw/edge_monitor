"""告警引擎单元测试：规则解析、指标提取、连续次数、冷却与恢复。"""

from alerts import AlertEngine, Rule, extract_metric, matches, parse_rules


def make_engine(clock, cooldown=600):
    rules = [
        Rule(id="cpu_high", name="CPU 高", metric="cpu.usage_percent", op=">", threshold=85, consecutive=2),
        Rule(id="node_offline", name="离线", metric="online", op="==", threshold=False, severity="critical", consecutive=2),
    ]
    return AlertEngine(rules, cooldown=cooldown, clock=clock)


def sample(cpu=10, online=True):
    return {"online": online, "cpu": {"usage_percent": cpu}, "disk": [{"usage_percent": 40}]}


def test_parse_rules_defaults():
    rules = parse_rules([{"id": "a", "metric": "cpu.usage_percent", "threshold": 90}])
    assert rules[0].name == "a"
    assert rules[0].op == ">"
    assert rules[0].severity == "warning"
    assert rules[0].consecutive == 1
    assert parse_rules([{"metric": "x"}, {"id": "ok"}])[0].id == "ok"


def test_extract_metric():
    s = {"cpu": {"usage_percent": 42.5}, "disk": [{"usage_percent": 30}, {"usage_percent": 88}], "online": True}
    assert extract_metric(s, "cpu.usage_percent") == 42.5
    assert extract_metric(s, "disk.usage_percent") == 88
    assert extract_metric(s, "online") is True
    assert extract_metric(s, "missing.path") is None
    assert extract_metric({"online": False}, "online") is False


def test_matches_operators():
    assert matches(90, ">", 85)
    assert not matches(85, ">", 85)
    assert matches(85, ">=", 85)
    assert matches(True, "==", True)
    assert matches(False, "==", False)
    assert not matches(False, "==", True)
    assert not matches(None, ">", 0)
    assert matches("warn", "!=", "critical")


def test_consecutive_threshold_and_resolution():
    now = [1000.0]
    engine = make_engine(lambda: now[0])

    assert engine.evaluate("n1", "节点1", sample(cpu=95)) == []  # 第 1 次，不够连续次数
    firing = engine.evaluate("n1", "节点1", sample(cpu=95))
    assert [e.kind for e in firing] == ["firing"]
    assert firing[0].rule.id == "cpu_high"

    # 仍然超阈值：不重复通知
    assert engine.evaluate("n1", "节点1", sample(cpu=96)) == []

    resolved = engine.evaluate("n1", "节点1", sample(cpu=10))
    assert [e.kind for e in resolved] == ["resolved"]
    assert engine.active() == []


def test_cooldown_suppresses_flapping():
    now = [1000.0]
    engine = make_engine(lambda: now[0], cooldown=600)

    engine.evaluate("n1", "节点1", sample(cpu=95))
    assert engine.evaluate("n1", "节点1", sample(cpu=95))[0].kind == "firing"

    engine.evaluate("n1", "节点1", sample(cpu=10))  # 恢复
    now[0] += 10  # 冷却期内再次触发
    engine.evaluate("n1", "节点1", sample(cpu=95))
    assert engine.evaluate("n1", "节点1", sample(cpu=95)) == []

    now[0] += 700  # 冷却结束
    assert engine.evaluate("n1", "节点1", sample(cpu=95))[0].kind == "firing"


def test_offline_rule_and_snapshot():
    now = [1000.0]
    engine = make_engine(lambda: now[0])
    offline = {"online": False, "status": "offline"}

    assert engine.evaluate("n2", "节点2", offline) == []
    events = engine.evaluate("n2", "节点2", offline)
    assert [e.kind for e in events] == ["firing"]
    assert events[0].rule.severity == "critical"

    active = engine.active()
    assert active and active[0]["rule_id"] == "node_offline"

    # 离线节点的 cpu 指标取不到，不应误报
    assert all(a["rule_id"] != "cpu_high" for a in active)


def test_reset():
    now = [1000.0]
    engine = make_engine(lambda: now[0])
    engine.evaluate("n1", "节点1", sample(cpu=95))
    engine.evaluate("n1", "节点1", sample(cpu=95))
    assert engine.active()
    engine.reset()
    assert engine.active() == []
