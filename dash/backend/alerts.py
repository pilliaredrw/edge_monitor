"""告警规则引擎。

规则形如::

    - id: cpu_high
      name: CPU 使用率过高
      metric: cpu.usage_percent
      op: ">"
      threshold: 85
      severity: warning
      consecutive: 2

* ``metric`` 支持点号路径，以及两个虚拟指标：
  - ``online``：节点是否可达（布尔）；
  - ``disk.usage_percent``：所有磁盘分区中最高使用率。
* ``consecutive``：连续满足 N 次才触发，避免毛刺误报。
* ``cooldown``：同一 (节点, 规则) 在冷却期内不再重复推送，抑制抖动刷屏。
* 恢复时发送一次 resolved 事件，之后状态归零。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

SEVERITY_ORDER = {"info": 0, "warning": 1, "critical": 2}
SEVERITY_LABEL = {"info": "提示", "warning": "警告", "critical": "严重"}

_NUMERIC_OPS: dict[str, Callable[[float, float], bool]] = {
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
}


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    metric: str
    op: str = ">"
    threshold: float | bool = 0
    severity: str = "warning"
    consecutive: int = 1
    enabled: bool = True


@dataclass
class AlertEvent:
    kind: str  # firing | resolved
    node_id: str
    node_name: str
    rule: Rule
    value: Any
    at: float = field(default_factory=time.time)

    @property
    def key(self) -> tuple[str, str]:
        return self.node_id, self.rule.id

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "node_id": self.node_id,
            "node_name": self.node_name,
            "rule_id": self.rule.id,
            "rule_name": self.rule.name,
            "severity": self.rule.severity,
            "metric": self.rule.metric,
            "value": self.value,
            "threshold": self.rule.threshold,
            "op": self.rule.op,
            "at": datetime.fromtimestamp(self.at, tz=timezone.utc).isoformat(timespec="seconds"),
        }


def parse_rules(raw: Iterable[dict[str, Any]] | None) -> list[Rule]:
    rules: list[Rule] = []
    for item in raw or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        rules.append(
            Rule(
                id=str(item["id"]),
                name=str(item.get("name") or item["id"]),
                metric=str(item.get("metric") or "online"),
                op=str(item.get("op") or ">"),
                threshold=item.get("threshold", 0),
                severity=str(item.get("severity") or "warning"),
                consecutive=max(1, int(item.get("consecutive") or 1)),
                enabled=bool(item.get("enabled", True)),
            )
        )
    return rules


def extract_metric(sample: dict[str, Any], metric: str) -> Any:
    """从节点采样中取出指标值，取不到返回 ``None``。"""

    if metric == "online":
        return bool(sample.get("online", sample.get("status") == "online"))
    if metric == "disk.usage_percent":
        disks = sample.get("disk") or []
        values = [d.get("usage_percent") for d in disks if isinstance(d, dict)]
        values = [float(v) for v in values if v is not None]
        return max(values) if values else None
    current: Any = sample
    for part in metric.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _to_number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def matches(value: Any, op: str, threshold: Any) -> bool:
    """判断指标值是否满足规则条件（容错处理，不抛异常）。"""

    if value is None:
        return False
    if op in _NUMERIC_OPS:
        left, right = _to_number(value), _to_number(threshold)
        if left is None or right is None:
            return False
        return _NUMERIC_OPS[op](left, right)
    if op == "==":
        if isinstance(threshold, bool) or isinstance(value, bool):
            return bool(value) == bool(threshold)
        return str(value).lower() == str(threshold).lower()
    if op == "!=":
        if isinstance(threshold, bool) or isinstance(value, bool):
            return bool(value) != bool(threshold)
        return str(value).lower() != str(threshold).lower()
    return False


@dataclass
class _NodeRuleState:
    count: int = 0
    active: bool = False
    last_notified: float = 0.0


class AlertEngine:
    """有状态的告警判定器：喂入采样，产出事件。"""

    def __init__(
        self,
        rules: Iterable[Rule],
        cooldown: float = 600,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.rules = [r for r in rules if r.enabled]
        self.cooldown = max(0.0, float(cooldown))
        self._clock = clock
        self._state: dict[tuple[str, str], _NodeRuleState] = {}

    def _state_for(self, key: tuple[str, str]) -> _NodeRuleState:
        return self._state.setdefault(key, _NodeRuleState())

    def evaluate(self, node_id: str, node_name: str, sample: dict[str, Any]) -> list[AlertEvent]:
        events: list[AlertEvent] = []
        now = self._clock()
        for rule in self.rules:
            state = self._state_for((node_id, rule.id))
            value = extract_metric(sample, rule.metric)
            satisfied = matches(value, rule.op, rule.threshold)

            if satisfied:
                state.count += 1
                if state.active:
                    continue
                if state.count < rule.consecutive:
                    continue
                if state.last_notified and now - state.last_notified < self.cooldown:
                    # 处于冷却期：达到条件也不重复推送
                    continue
                state.active = True
                state.last_notified = now
                events.append(AlertEvent("firing", node_id, node_name, rule, value, now))
            else:
                if state.active:
                    events.append(AlertEvent("resolved", node_id, node_name, rule, value, now))
                state.active = False
                state.count = 0

        return events

    def active(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for (node_id, rule_id), state in self._state.items():
            if not state.active:
                continue
            rule = next((r for r in self.rules if r.id == rule_id), None)
            if rule is None:
                continue
            result.append(
                {
                    "node_id": node_id,
                    "rule_id": rule.id,
                    "rule_name": rule.name,
                    "severity": rule.severity,
                    "metric": rule.metric,
                    "threshold": rule.threshold,
                    "op": rule.op,
                    "since": datetime.fromtimestamp(state.last_notified, tz=timezone.utc).isoformat(
                        timespec="seconds"
                    ),
                }
            )
        return sorted(result, key=lambda a: -SEVERITY_ORDER.get(a["severity"], 0))

    def reset(self) -> None:
        self._state.clear()
