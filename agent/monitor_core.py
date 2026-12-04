"""节点采集核心：把 psutil 的原始数据整理成稳定、可读的 JSON 结构。

字段约定（聚合端与前端都依赖这个结构，改动需同步）：

``cpu``      usage_percent / cores / load1 / load5 / load15
``memory``   total_gb / available_gb / used_gb / usage_percent
``disk``     [{mountpoint, fstype, total_gb, used_gb, usage_percent}]
``system``   hostname / platform / boot_time / uptime_seconds
"""

from __future__ import annotations

import os
import platform
import socket
import time
from typing import Any

import psutil

GIB = 1024 ** 3
_FAKE_FS = {"tmpfs", "devtmpfs", "squashfs", "ramfs", "proc", "sysfs"}


def _gb(value: float) -> float:
    return round(value / GIB, 2)


def get_memory_info() -> dict[str, Any]:
    mem = psutil.virtual_memory()
    return {
        "total_gb": _gb(mem.total),
        "available_gb": _gb(mem.available),
        "used_gb": _gb(mem.total - mem.available),
        "usage_percent": float(mem.percent),
    }


def get_cpu_info() -> dict[str, Any]:
    # interval=0.2 采样：兼顾准确度与响应速度（阻塞 200ms，对 5s 轮询可接受）
    usage = float(psutil.cpu_percent(interval=0.2))
    load: dict[str, float | None] = {"load1": None, "load5": None, "load15": None}
    try:
        load1, load5, load15 = psutil.getloadavg()
        load.update({"load1": round(load1, 2), "load5": round(load5, 2), "load15": round(load15, 2)})
    except (AttributeError, OSError):  # pragma: no cover - 个别平台不支持
        pass
    return {
        "usage_percent": round(usage, 1),
        # 兼容旧前端/旧接口命名
        "cpu_usage_percent": round(usage, 1),
        "cores": psutil.cpu_count(logical=True),
        "cpu_cores": psutil.cpu_count(logical=True),
        **load,
    }


def get_disk_info() -> list[dict[str, Any]]:
    disks: list[dict[str, Any]] = []
    for part in psutil.disk_partitions(all=False):
        if part.fstype in _FAKE_FS:
            continue
        # 容器里的 /etc/resolv.conf、/etc/hosts 之类是单文件 bind mount，
        # 会被列成独立「分区」，但它们不是真正的磁盘，跳过。
        if not os.path.isdir(part.mountpoint):
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            # Windows 上空的读卡器/光驱会抛错，跳过即可
            continue
        if usage.total <= 0:
            continue
        disks.append(
            {
                "mountpoint": part.mountpoint,
                "fstype": part.fstype,
                "total_gb": _gb(usage.total),
                "used_gb": _gb(usage.used),
                "usage_percent": float(usage.percent),
            }
        )

    # 容器里根分区常常是 overlay，psutil 的 all=False 不会列出来；
    # 一个分区都没拿到时至少补一条 /，避免面板显示「无磁盘数据」。
    if not disks:
        try:
            usage = psutil.disk_usage("/")
        except OSError:
            return disks
        disks.append(
            {
                "mountpoint": "/",
                "fstype": "rootfs",
                "total_gb": _gb(usage.total),
                "used_gb": _gb(usage.used),
                "usage_percent": float(usage.percent),
            }
        )
    return disks


def get_system_info() -> dict[str, Any]:
    boot = psutil.boot_time()
    return {
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "boot_time": int(boot),
        "uptime_seconds": int(time.time() - boot),
    }


def collect() -> dict[str, Any]:
    """一次性采集全部指标。"""

    return {
        "timestamp": int(time.time()),
        "cpu": get_cpu_info(),
        "memory": get_memory_info(),
        "disk": get_disk_info(),
        "system": get_system_info(),
    }


if __name__ == "__main__":  # pragma: no cover - 手工调试入口
    import json

    print(json.dumps(collect(), ensure_ascii=False, indent=2))
