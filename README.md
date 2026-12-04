# Edge Monitor

![CI](https://img.shields.io/github/actions/workflow/status/pilliaredrw/edge_monitor/ci.yml?label=CI&style=flat-square)
![Deploy](https://img.shields.io/github/actions/workflow/status/pilliaredrw/edge_monitor/deploy.yml?label=Deploy&style=flat-square)
![Python](https://img.shields.io/badge/Python-3.11%2B-blue?style=flat-square&logo=python)
![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688?style=flat-square&logo=fastapi)
![Vue3](https://img.shields.io/badge/Frontend-Vue.js_3-4FC08D?style=flat-square&logo=vue.js)
![Docker](https://img.shields.io/badge/Deployment-Docker-2496ED?style=flat-square&logo=docker)

> 面向个人 / 小团队的轻量节点监控与告警聚合：一个页面看全部机器，阈值触发后自动推送到
> Telegram、企业微信、钉钉、微信（Server酱）或自定义 Webhook。

## 为什么是它

Prometheus + Grafana 很强，但要维护一套时序库、告警规则和面板，对「几台云主机 + 家里设备」
来说太重。Edge Monitor 只做三件事：

1. **看**：一个仪表盘看所有节点的 CPU / 内存 / 磁盘 / 在线状态 / 延迟；
2. **算**：聚合端拉取数据并按规则判定（连续次数、冷却窗口、恢复通知）；
3. **叫**：触发后群发到 IM，手机第一时间收到。

## 架构

```mermaid
graph LR
    subgraph 被监控机器
        A1[Agent · Linux]
        A2[Agent · Windows]
        A3[Agent · 树莓派/内网]
    end

    subgraph 聚合端
        AGG[FastAPI Aggregator<br/>并发拉取 + 告警引擎]
        CFG[(config.yaml<br/>热重载)]
        CFG -.-> AGG
    end

    subgraph 通知渠道
        TG[Telegram]
        WC[企业微信]
        DT[钉钉]
        SC[Server酱 → 微信]
        WH[自定义 Webhook]
    end

    A1 -->|GET /system/status| AGG
    A2 -->|GET /system/status| AGG
    A3 -->|GET /system/status| AGG
    AGG -->|轮询 /api/status| WEB[Vue3 仪表盘]
    AGG -->|告警事件| TG & WC & DT & SC & WH
```

- **PULL 架构**：节点只需暴露 HTTP 接口，不要求能访问聚合端，适合 NAT / 反向代理场景。
- **无状态探针**：Agent 只依赖 `psutil`，一个二进制/容器即可上线。
- **配置与密钥分离**：`config.yaml` 只写 `${ENV}` 占位符，真实 token 走环境变量 / GitHub Secrets。

## 快速开始（本地 5 分钟）

```bash
# 0. 准备环境
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -r agent/requirements.txt -r dash/backend/requirements.txt

# 1. 起探针（终端 A，仓库根目录）
export AGENT_TOKEN=test_token        # Windows PowerShell: $env:AGENT_TOKEN='test_token'
python -m uvicorn agent.monitor:app --port 8000

# 2. 起聚合端（终端 B）
cp dash/backend/config.example.yaml dash/backend/config.yaml   # 按需改节点
cd dash/backend && python -m uvicorn dash:app --port 9000

# 3. 起前端（终端 C）
cd dash/frontend && npm install && npm run dev
```

打开 <http://127.0.0.1:5173>（Vite 默认端口），即可看到节点卡片与告警。

验证接口：

```bash
curl -H "Authorization: Bearer test_token" localhost:8000/system/status
curl localhost:9000/api/status
curl -X POST localhost:9000/api/alerts/test          # 测试通知渠道
```

## 配置说明

`dash/backend/config.yaml`（从 `config.example.yaml` 复制，**不要提交真实文件**）：

```yaml
global:
  interval: 60                 # 后台巡检间隔（秒）
  timeout: 5.0                 # 单节点超时
  auth_token: "${AGENT_TOKEN}" # 全局 token，环境变量注入

nodes:
  - id: us-la-01               # 唯一 id，用于告警去重
    name: "🇺🇸 LA 云主机"
    url: "http://198.51.100.10:8000"
    # token: "${US_LA_TOKEN}"  # 可选：节点独立 token
```

### 告警规则

```yaml
alerts:
  enabled: true
  cooldown: 600      # 同一「节点 + 规则」冷却期（秒），抑制抖动刷屏
  rules:
    - id: cpu_high
      name: CPU 使用率过高
      metric: cpu.usage_percent   # 支持点号路径
      op: ">"                     # > >= < <= == !=
      threshold: 85
      severity: warning           # info / warning / critical
      consecutive: 2              # 连续命中 N 次才触发
```

| 指标 | 含义 |
| --- | --- |
| `cpu.usage_percent` | CPU 使用率 |
| `memory.usage_percent` | 内存使用率 |
| `disk.usage_percent` | 所有分区中最高的磁盘使用率 |
| `system.uptime_seconds` | 已运行秒数（可做「刚重启」告警） |
| `online` | 节点是否可达（布尔，可配 `threshold: false` 做离线告警） |

判定逻辑：连续 `consecutive` 次满足 → `firing`；从满足变为不满足 → `resolved`（恢复通知）。
冷却期内不重复推送，冷却结束后再次触发会重新通知。

### 通知渠道

在 `config.yaml` 里把对应渠道的 `enabled` 改为 `true`，并把密钥放进环境变量
（`.env` 或服务器上的 `/opt/edge_manager/.env`）。

| 渠道 | 需要配置 | 获取方式 |
| --- | --- | --- |
| Telegram | `TG_BOT_TOKEN`、`TG_CHAT_ID` | 找 [@BotFather](https://t.me/BotFather) 建 bot；`chat_id` 可用 [@userinfobot](https://t.me/userinfobot) 查 |
| 企业微信 | `WECOM_WEBHOOK` | 群设置 → 群机器人 → 添加 → 复制 Webhook（可绑定微信接收） |
| 钉钉 | `DINGTALK_WEBHOOK`、`DINGTALK_SECRET` | 群设置 → 智能群助手 → 添加机器人 → 安全设置选「加签」 |
| Server酱（微信） | `SERVERCHAN_SENDKEY` | [sct.ftqq.com](https://sct.ftqq.com) 微信扫码登录后获取 SendKey |
| 通用 Webhook | `GENERIC_WEBHOOK` | 任意接收 `POST JSON {title, text}` 的服务 |

> 个人微信没有官方机器人 API，通常用「企业微信（可绑定微信）」或「Server酱」两种方式间接推送。

## 部署

仓库自带 GitHub Actions：`push main` → 跑测试 → 构建前端 → scp 到服务器 → 重建聚合端容器。

> 想先搭一台免备案的演示机？见 [docs/DEPLOY-DEMO.md](docs/DEPLOY-DEMO.md)（阿里云轻量香港
> 2 核 2G，`deploy/setup.sh` 一键装 Docker + Nginx，浏览器直接访问 `http://<IP>:8080`）。

**正在跑的演示环境**：<https://47-76-32-149.sslip.io>（阿里云轻量 · 中国香港 · 2C2G/40G · Ubuntu 24.04，
演示机自己既是聚合端也是唯一节点，`push main` 会自动更新；`http://47.76.32.149:8080` 仍可用）。
HTTPS 由 Caddy 自动申请 Let's Encrypt 证书，域名用 `sslip.io` 把 IP 反解成主机名，不需要自己买域名。
这台机是临时的、按月计费，不保证长期在线；想要自己的实例，照 [docs/DEPLOY-DEMO.md](docs/DEPLOY-DEMO.md) 走一遍即可。

需要在仓库 Secrets 中配置：

| Secret | 说明 |
| --- | --- |
| `REMOTE_HOST` / `REMOTE_USER` | 部署目标服务器 |
| `SSH_PRIVATE_KEY` | 部署私钥 |
| `AGENT_TOKEN` | 探针鉴权 token |

服务器上需要准备：

```bash
# /opt/edge_manager/config.yaml   实际节点与规则配置（不入库）
# /opt/edge_manager/.env          通知渠道密钥
docker ps --filter name=edge-aggregator-run
```

探针端单独部署：

```bash
cd agent
cp .env.example .env && vim .env        # 填入 AGENT_TOKEN
docker compose up -d --build            # 构建上下文为仓库根目录
```

## 目录结构

```
agent/                 探针：FastAPI + psutil，跨平台采集
dash/backend/          聚合端：并发拉取、告警引擎、通知分发
  ├─ config.py         配置加载 / 热重载 / 环境变量展开
  ├─ alerts.py         规则与状态机（纯逻辑，可单测）
  ├─ notifiers.py      渠道实现与消息渲染（钉钉加签等）
  └─ dash.py           HTTP 路由 + 后台巡检任务
dash/frontend/         Vue3 + Vite + Tailwind 仪表盘
tests/                 pytest 单元测试（告警引擎 / 加签 / 配置）
deploy/                演示机初始化脚本（setup.sh）与 Nginx 站点配置
docs/DESIGN.md         设计文档（目标、取舍、路线图）
docs/DEPLOY-DEMO.md    演示机购买与部署手册
SECURITY.md            安全说明与历史去敏记录
```

## 测试

```bash
pip install -r dash/backend/requirements.txt -r tests/requirements-dev.txt
python -m pytest
```

## 路线图

- [x] 并发聚合接口 `/api/status`（前端一次请求拿全量）
- [x] 告警规则引擎 + 多渠道路由 + 测试通知
- [x] 磁盘 / 运行时长 / 负载采集，Windows 兼容
- [ ] 历史采样（SQLite）与趋势图
- [ ] 节点分组、标签过滤、告警静默时段
- [ ] 页面内编辑规则（当前改 YAML 热重载生效）
- [ ] 单文件二进制 agent（PyInstaller），免 Python 环境

## 安全说明

历史上仓库中出现过真实节点 IP 与一处示例密钥，已通过 `git filter-repo` 重写全部提交记录
并强推；细节与轮换建议见 [SECURITY.md](SECURITY.md)。本项目未指定开源许可证。
