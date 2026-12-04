"""Edge Monitor 探针（Agent）。

部署在被监控机器上，暴露两个接口：

* ``GET /``               健康检查，无需鉴权；
* ``GET /system/status``  系统指标，需要 ``Authorization: Bearer <AGENT_TOKEN>``。

设计要点：无状态、零外部依赖（只有 psutil + FastAPI），因此可以跑在
云主机、树莓派、办公 PC（Windows）等任何有 Python 的环境里。
"""

from __future__ import annotations

import hmac
import logging
import os
import time
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

import agent.monitor_core as monitor_core

logger = logging.getLogger("edge.agent")
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))

API_TOKEN = os.getenv("AGENT_TOKEN", "")
if not API_TOKEN:
    logger.warning("未设置 AGENT_TOKEN，所有 /system/status 请求都会被拒绝")

app = FastAPI(title="Edge Monitor Agent", version="2.0.0")
security_scheme = HTTPBearer(auto_error=False)


def verify_token(credentials: HTTPAuthorizationCredentials | None = Depends(security_scheme)) -> str:
    """常量时间比较 token，避免时序侧信道；未配置 token 时一律拒绝。"""

    if not API_TOKEN:
        raise HTTPException(status_code=503, detail="AGENT_TOKEN not configured")
    if credentials is None or not hmac.compare_digest(credentials.credentials, API_TOKEN):
        raise HTTPException(status_code=403, detail="Invalid or missing token")
    return credentials.credentials


@app.get("/")
def root() -> dict[str, str]:
    return {"status": "running", "message": "Edge Monitor Agent is active"}


@app.get("/system/status", dependencies=[Depends(verify_token)])
def get_system_status() -> dict:
    started = time.perf_counter()
    payload = monitor_core.collect()
    payload["timestamp_iso"] = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
    payload["sample_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return payload


if __name__ == "__main__":  # pragma: no cover - 本地调试
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
