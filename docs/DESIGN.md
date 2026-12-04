# Edge Monitor 设计文档

> 版本：v2（2026-12）　状态：已实现并通过测试

## 1. 背景与目标

Edge Monitor 起源于一个很具体的需求：手上有一批分散的主机——几台海外的云 VPS、
家里的 Windows 工作站、树莓派和内网设备——想知道它们「还活着吗、扛得住吗」，并且
在磁盘快满或机器掉线时**第一时间在手机上收到通知**。

早期版本的定位只是「一个能看的仪表盘」，v2 把它收敛为一个更明确的目标：

> **面向个人与小团队的轻量级节点监控与告警聚合器。**
> 不做完整 APM，不做时序数据库，只做「看 + 算 + 叫」三件事，且部署成本趋近于零。

### 1.1 目标用户

- 个人：自建博客 / 网盘 / 游戏服的几台机器；
- 小团队：10~50 台边缘节点，没有专职运维；
- 场景：云主机 + 家庭宽带 + 内网设备混合、大多不可被聚合端直连（NAT 后）。

### 1.2 非目标

- 不替代 Prometheus/Grafana：不做长周期时序存储、查询语言、告警抑制树；
- 不做远程执行/批量运维（不是 Ansible）；
- 不做多租户 SaaS：单实例、单团队使用。

## 2. 设计原则

| 原则 | 含义 | 落地方式 |
| --- | --- | --- |
| 轻 | 一条命令起服务，依赖少 | Agent 仅 psutil；聚合端 FastAPI + httpx + PyYAML |
| 拉优于推 | 节点通常没有公网入口 | 聚合端 PULL，节点只暴露 `/system/status` |
| 配置即代码 | 节点与规则可版本化，但密钥不入库 | `config.yaml` + `${ENV}` 占位符，热重载 |
| 失败可见 | 挂掉的节点也要出现在页面上 | 不可达节点返回结构化 `offline` 采样，而不是被过滤 |
| 通知克制 | 告警要叫醒人，但不能刷屏 | 连续命中次数 + 冷却窗口 + 恢复通知 |

## 3. 总体架构

```
┌────────────┐   GET /system/status   ┌───────────────────────────┐
│  Agent(s)  │ ◄───────────────────── │  Aggregator (FastAPI)     │
│ psutil     │    Bearer AGENT_TOKEN  │  ├ collect() 并发拉取      │
└────────────┘                        │  ├ AlertEngine 规则判定    │
                                      │  ├ Notifier 分发           │
┌────────────┐   GET /api/status      │  └ 后台 poll_loop 巡检     │
│ Vue3 仪表盘 │ ◄───────────────────── └───────────┬───────────────┘
└────────────┘                                     │ 告警事件
                                    ┌──────────────┼──────────────┬──────────┐
                                    ▼              ▼              ▼          ▼
                                Telegram        企业微信         钉钉     Server酱/Webhook
```

### 3.1 组件职责

- **Agent**（`agent/`）：单进程 FastAPI，暴露两个只读接口，使用 `psutil` 采集。零状态、
  无持久化，容器化后即插即用。
- **Aggregator**（`dash/backend/`）：
  - `config.py`：YAML 加载、环境变量展开、mtime 热重载；
  - `alerts.py`：纯逻辑规则引擎（可独立单测）；
  - `notifiers.py`：渠道适配与消息渲染；
  - `dash.py`：HTTP 路由、后台巡检任务、并发拉取。
- **Frontend**（`dash/frontend/`）：Vue3 + Vite + Tailwind，单页仪表盘，5 秒轮询
  `/api/status`。

## 4. 关键设计决策

### 4.1 为什么是 PULL 而不是 PUSH/只读注册

- 节点多在内网或 NAT 后，无法被聚合端直接访问；PULL 需要节点有可访问入口，
  **恰好云主机都有**；家用设备则通过内网 / 跳板暴露一个端口即可。
- 免去「Agent 主动上报」带来的时序写入与状态同步问题，聚合端保持无状态。
- 代价：聚合端需持有节点 token；节点掉线表现为超时，而不是「上报中断」。

### 4.2 告警规则放在聚合端

规则天然需要「多节点横向比较」（例如同一机房全部掉线），且配置改动能一处生效、
无需逐节点部署。规则 = `metric + op + threshold + consecutive + severity`。

### 4.3 告警状态机

每个 `(node_id, rule_id)` 维护 `count`（连续命中数）与 `active`（是否已告警）：

```
sample → matches? ──否──► 若 active 则 resolved（发送恢复通知），count=0
                 └─是──► count += 1
                          count >= consecutive?
                            ├─ 否：静默等待下一次
                            └─ 是：若 active 且未过冷却 → 抑制
                                   否则 firing（发送告警），active=true，记录 last_notified
```

- `consecutive` 过滤瞬时毛刺（例如一次 `df` 抖动）；
- `cooldown` 保证长时间故障不会每轮都推；过期后仍持续故障会再次提醒；
- 恢复通知只发一次，与告警对称。

### 4.4 配置热重载

`ConfigLoader` 在每次读取时比较 `mtime`；变化则重新解析 `config.yaml`，并回调
`rebuild(loader)` 重建通知渠道对象（渠道配置里可能有新增/删除的 {@code enabled}）。
好处：改规则/换 webhook 不需要重启聚合端。代价：与运行中的巡检存在极小的
竞态，通过 `state.lock` 串行化 refresh 缓解。

### 4.5 安全模型

- **鉴权**：Agent 用 `hmac.compare_digest` 常量时间比较；未配置 token 时返回 503 而非放行。
- **密钥**：`config.yaml` 只写 `${VAR}`；真实值放 `.env`（服务器 `/opt/edge_manager/.env`）
  或 CI Secrets；`config.yaml` 进 `.gitignore`。
- **传输**：公网节点建议前置 Nginx + TLS（文档给出 443 反代 8000 的示例思路）。
- **CORS**：仅在显式设置 `CORS_ORIGINS` 时开启，默认关闭。
- **历史**：v2 之前的历史提交曾含真实 IP 与示例密钥，已用 `git filter-repo` 全量重写，
  详见 `SECURITY.md`。

## 5. 数据模型（接口契约）

### 5.1 Agent `GET /system/status`

```json
{
  "timestamp": 1796361043,
  "timestamp_iso": "2026-12-04T05:10:44+00:00",
  "sample_ms": 1176.7,
  "cpu": {"usage_percent": 5.9, "cpu_usage_percent": 5.9, "cores": 22, "cpu_cores": 22,
          "load1": 0.0, "load5": 0.0, "load15": 0.0},
  "memory": {"total_gb": 31.47, "available_gb": 4.76, "used_gb": 26.71, "usage_percent": 84.9},
  "disk": [{"mountpoint": "C:\\", "fstype": "NTFS", "total_gb": 476.0,
            "used_gb": 449.65, "usage_percent": 94.5}],
  "system": {"hostname": "PILLIAREDRW", "platform": "Windows-11-10.0.26200-SP0",
             "boot_time": 1796207110, "uptime_seconds": 153934}
}
```

### 5.2 Aggregator `GET /api/status`

```json
{
  "summary": {"total": 3, "online": 1, "offline": 2, "updated_at": "..."},
  "nodes": [
    {"node_id": "us-la-01", "node_name": "🇺🇸 LA 云主机", "status": "online",
     "online": true, "latency_ms": 12.3, "error": null, "cpu": {}, "memory": {},
     "disk": [], "system": {}}
  ],
  "alerts": [{"node_id": "...", "rule_id": "disk_high", "rule_name": "磁盘使用率过高",
              "severity": "critical", "metric": "disk.usage_percent", "threshold": 90,
              "op": ">", "since": "..."}],
  "events": [{"kind": "firing", "...": "..."}],
  "notifiers": [{"name": "telegram", "enabled": false}],
  "alerts_enabled": true
}
```

不可达节点同样出现在 `nodes` 中，带 `status: "offline"` 与 `error` 字段——**失败可见**
是仪表盘的第一性要求。

## 6. 新方向

### 6.1 消息聚合：从「告警源」到「告警中心」

v2 把通知渠道从「一个 webhook」扩展为五个适配器（Telegram / 企业微信 / 钉钉 /
Server酱 / 通用 Webhook），并统一了消息渲染与发送接口。下一步的方向是：

1. **入站聚合**：不止本系统的告警，也接收 GitHub Actions、Uptime Kuma、Grafana
   Webhook 等外部事件，统一格式化后转发到各 IM；
2. **路由规则**：按 severity / 节点分组 / 时间段（免夜间打扰）决定发往哪个渠道；
3. **个人微信双通道**：企业微信群机器人（可绑定微信）与 Server酱 并行，覆盖不同网络环境。

### 6.2 历史与趋势

SQLite 落盘`(node_id, metric, ts, value)`，仪表盘叠加 24h/7d 趋势；采样保留 7 天，
单节点数据量 < 5MB/天。

### 6.3 零部署探针

PyInstaller 打包单文件 Agent（含 psutil），通过 GitHub Releases 分发；
Windows 可用计划任务 + `agent.exe` 直接跑，免 Python。

## 7. 路线图

| 阶段 | 内容 | 状态 |
| --- | --- | --- |
| v1 | 单机采集 + 手动查看 | 已发布 |
| v2 | 并发聚合、告警引擎、多渠道通知、热重载、测试与 CI | 已实现 |
| v2.1 | 告警路由规则、静默时段、页面内编辑规则 | 规划中 |
| v3 | SQLite 历史 + 趋势图、入站 webhook 聚合 | 规划中 |

## 8. 风险与取舍

- **超时 vs 准确**：单节点超时默认 5s，离线判定依赖超时，网络抖动可能误报——用
  `consecutive >= 2` 缓解。
- **无状态聚合端重启**：告警状态（active/count）在内存中，重启后退避会重发一轮；
  对个人规模可接受，v3 可落盘。
- **轮询放大**：N 节点 × 每 60s 一次请求，50 节点约 1 QPS，远低于任何限流阈值。
