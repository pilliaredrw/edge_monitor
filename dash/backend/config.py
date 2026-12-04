"""配置加载：支持热重载、环境变量占位符与缺失回退。

设计要点
--------
* 所有字符串值都支持 ``${ENV_NAME}`` 占位符，运行时展开为环境变量。
  这样 ``config.yaml`` 可以安全入库，真实密钥只存在于环境变量 / GitHub Secrets。
* 文件按 mtime 热重载：把节点、规则、通知渠道写进配置后无需重启容器。
* 仓库里只跟踪 ``config.example.yaml``；``config.yaml`` 被 .gitignore 忽略，
  容器首次启动没有挂载配置时回退到示例文件，保证不会因为缺文件起不来。
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Callable

import yaml

logger = logging.getLogger(__name__)

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

DEFAULT_TIMEOUT = 5.0
DEFAULT_INTERVAL = 60


def expand_env(value: Any) -> Any:
    """递归展开 ``${VAR}`` 占位符，未定义的变量展开为空串。"""

    if isinstance(value, str):
        return _ENV_PATTERN.sub(lambda m: os.getenv(m.group(1), ""), value)
    if isinstance(value, dict):
        return {k: expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_env(v) for v in value]
    return value


def normalise(raw: dict[str, Any] | None) -> dict[str, Any]:
    """补齐默认值，保证下游代码无需到处 ``.get``。"""

    cfg: dict[str, Any] = dict(raw or {})
    glob = dict(cfg.get("global") or {})
    glob.setdefault("timeout", DEFAULT_TIMEOUT)
    glob.setdefault("interval", DEFAULT_INTERVAL)
    glob.setdefault("auth_token", "")
    cfg["global"] = glob
    cfg.setdefault("nodes", [])
    cfg.setdefault("alerts", {})
    cfg.setdefault("notifiers", {})
    return cfg


class ConfigLoader:
    """带热重载的配置读取器。"""

    def __init__(
        self,
        path: str | Path,
        fallback: str | Path | None = None,
        on_reload: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.path = Path(path)
        self.fallback = Path(fallback) if fallback else None
        self.on_reload = on_reload
        self._cfg: dict[str, Any] | None = None
        self._mtime: float = -1.0
        self._source: Path | None = None

    @property
    def source(self) -> Path | None:
        return self._source

    def load(self, force: bool = False) -> dict[str, Any]:
        source = self.path if self.path.exists() else self.fallback
        if source is None or not source.exists():
            raise FileNotFoundError(f"找不到配置文件: {self.path}")

        mtime = source.stat().st_mtime
        if self._cfg is not None and not force and mtime <= self._mtime:
            return self._cfg

        with source.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
        cfg = normalise(expand_env(raw))

        if self._cfg is not None:
            logger.info("检测到配置变更，已热重载: %s", source)
        self._cfg = cfg
        self._mtime = mtime
        self._source = source
        if self.on_reload is not None:
            self.on_reload(cfg)
        return cfg
