# Edge Monitor 演示机部署手册（阿里云轻量 香港 2核2G）

> 目标：一台免备案的轻量云，用 `http://<公网IP>:8080` 直接看仪表盘，不依赖域名与证书。
> 适用：阿里云轻量应用服务器（Lighthouse）香港地域，Ubuntu 24.04 / Debian 12。

## 1. 购买（你在控制台完成，约 5 分钟）

在 [阿里云轻量应用服务器控制台](https://swas.console.aliyun.com/) 创建实例：

| 选项 | 选择 |
| --- | --- |
| 地域 | **中国香港**（免备案） |
| 镜像 | **系统镜像 → Ubuntu 24.04**（不要选「应用镜像」，不需要预装宝塔） |
| 套餐 | 2 核 2G / 40 GiB ESSD / 200 Mbps 峰值 / 不限流量（新客约 68 元/年，秒杀 38 元） |
| 购买时长 | 1 年 |
| 实例名 | `edge-monitor-demo` |

创建后：

1. 在实例详情页「防火墙」放行端口：**22、8080**（TCP）。轻量的防火墙和云服务器安全组是两套，别只改一处。
2. 记录：公网 IP、root 密码（或上传 SSH 公钥）。
3. 本机验证连通：`ssh root@<IP>`（Windows 可直接 `ssh root@<IP>`，首次会问是否接受指纹）。

> 续费会恢复原价，演示结束后如果不再需要，记得在到期前退订/释放，避免自动续费。

## 2. 初始化（把仓库里的两个文件传上去，跑一次）

```bash
# 本机执行：上传初始化脚本与 nginx 配置
scp deploy/setup.sh deploy/nginx.edge-monitor.conf root@<IP>:/root/

# 登录服务器执行（幂等，可重复跑）
ssh root@<IP> 'bash /root/setup.sh /root/nginx.edge-monitor.conf'
```

脚本会做：装 Docker + Nginx → 建 `/opt/edge_manager`、`/var/www/edge_monitor` →
安装 `edge-monitor` 站点（8080 端口，`/api/` 反代到 `127.0.0.1:9000`）→ 开 Docker 自启。

## 3. 放配置与密钥（只在服务器上，不入库）

```bash
ssh root@<IP>
cd /opt/edge_manager

# 节点与告警规则
cat > config.yaml <<'YAML'
global:
  interval: 60
  timeout: 5.0
  auth_token: "${AGENT_TOKEN}"

nodes:
  - id: demo-self
    name: "演示机"
    # 探针与聚合端同在一个 docker 网络（edge-net）里，容器内用服务名互访
    url: "http://edge-agent:8000"

alerts:
  enabled: true
  cooldown: 600
  rules:
    - id: cpu_high
      name: CPU 使用率过高
      metric: cpu.usage_percent
      op: ">"
      threshold: 85
      severity: warning
      consecutive: 2
    - id: disk_high
      name: 磁盘使用率过高
      metric: disk.usage_percent
      op: ">"
      threshold: 90
      severity: critical
      consecutive: 2

notifiers:
  telegram:   { enabled: false, bot_token: "${TG_BOT_TOKEN}", chat_id: "${TG_CHAT_ID}" }
  wecom:      { enabled: false, webhook: "${WECOM_WEBHOOK}" }
  dingtalk:   { enabled: false, webhook: "${DINGTALK_WEBHOOK}", secret: "${DINGTALK_SECRET}" }
  serverchan: { enabled: false, sendkey: "${SERVERCHAN_SENDKEY}" }
  webhook:    { enabled: false, url: "${GENERIC_WEBHOOK}" }
YAML

# 通知渠道密钥（按需填写，留注释即可）
cat > .env <<'ENV'
AGENT_TOKEN=请换成随机串
# TG_BOT_TOKEN=
# TG_CHAT_ID=
# WECOM_WEBHOOK=
ENV
chmod 600 .env
```

演示机上没有 Agent 时，先把 `nodes` 里的 `demo-self` 换成你本机（Windows）的探针地址，
或暂时删掉该节点——页面会显示 0 节点，属正常。

想让演示机自己也出现在面板里，就在同一台机器上再起一个探针容器（见 4. 的手动步骤），
`edge-agent` 与 `edge-aggregator-run` 都接入 `edge-net` 网络，聚合端按服务名访问即可。

## 4. 部署

两个容器跑在同一台机上：`edge-agent`（探针，8000，只在 docker 内网）+
`edge-aggregator-run`（聚合端，9000，只监听回环）+ Nginx（8080 对外）。

- **手动第一次**（推荐，先把环境跑通）：

```bash
# 探针：仓库根目录为构建上下文（dockerfile 里 COPY agent/ ...）
cd /opt/edge_agent
docker build -f agent/dockerfile -t edge-monitor-agent:2.0.0 .
docker network create edge-net 2>/dev/null || true
docker run -d --name edge-agent --network edge-net --restart unless-stopped \
  -e AGENT_TOKEN=<随机串> edge-monitor-agent:2.0.0

# 聚合端
cd /opt/edge_manager
docker build -t edge-aggregator .
docker run -d --name edge-aggregator-run --network edge-net --restart unless-stopped \
  -p 127.0.0.1:9000:9000 \
  --env-file .env \
  -v /opt/edge_manager/config.yaml:/app/config.yaml \
  edge-aggregator

# 前端：本机构建后上传（或等 GitHub Actions 自动传）
cd dash/frontend && npm ci && npm run build
scp -r dist/* root@<IP>:/var/www/edge_monitor/
```

> 注意：聚合端容器里的 `127.0.0.1` 是容器自身，探针地址必须写
> `http://edge-agent:8000`（同一 docker 网络的服务名），否则会出现 `ConnectError`。

- **之后交给 CI**：在 GitHub 仓库 Settings → Secrets 中更新：

| Secret | 值 |
| --- | --- |
| `REMOTE_HOST` | 轻量云公网 IP |
| `REMOTE_USER` | `root` |
| `SSH_PRIVATE_KEY` | 与服务器 `~/.ssh/authorized_keys` 对应的**私钥**（RSA/Ed25519） |
| `AGENT_TOKEN` | 与服务器 `.env` 里一致 |

push 到 main 即触发 `.github/workflows/deploy.yml`。

## 5. 验收

```bash
curl -i http://<IP>:8080/                 # 200，返回仪表盘 HTML
curl -i http://<IP>:8080/api/status       # 200，返回 summary/nodes/alerts JSON
curl -X POST http://<IP>:8080/api/alerts/test \
  -H 'Content-Type: application/json' -d '{"channel":"telegram"}'   # 触发一条测试通知
```

浏览器打开 `http://<IP>:8080`，应看到节点卡片、告警横幅、通知渠道状态。

## 6. 常见问题

| 现象 | 排查 |
| --- | --- |
| 8080 打不开 | 阿里云轻量「防火墙」是否放行 8080；`ss -lntp \| grep 8080` 是否有 nginx |
| 页面空白但 `/api/status` 正常 | 前端 `dist` 没传到 `/var/www/edge_monitor`；`nginx -t` 与 `ls /var/www/edge_monitor` |
| `/api/status` 502 | 容器没起：`docker logs edge-aggregator-run`；端口映射是否为 `127.0.0.1:9000` |
| 通知不发 | `.env` 是否被容器读到（`--env-file`），`config.yaml` 里 `enabled: true`；看容器日志里的 `notify` 行 |
| Deploy 卡在 scp | `REMOTE_HOST`/`SSH_PRIVATE_KEY` 是否为这台新机；GitHub Actions 出口 IP 是否被防火墙拦截 |

## 7. 绑域名 + HTTPS（演示机已按此做完）

三步：DNS 加记录 → Caddy 反代 → 自动签发证书。

```bash
# 1) 在 DNS 服务商（演示机用的是 Cloudflare 上的 daze.su）加记录：
#    A  demo  ->  <公网 IP>      Proxy 先选 DNS only（灰云），TTL Auto

# 2) 服务器上装 Caddy，只做一次反向代理
apt-get install -y caddy
cat > /etc/caddy/Caddyfile <<'CFG'
demo.example.com {
    encode gzip
    reverse_proxy 127.0.0.1:8080
}
CFG
systemctl enable caddy && systemctl restart caddy   # 首次启动即走 http-01 签证书

# 3) 验收
curl -sS https://demo.example.com/api/status | head -c 200
```

要点：

- **为什么先用灰云**：Let's Encrypt 要直连 80 端口做 `http-01` 验证；开着 Cloudflare 代理（橙云）也能签，
  但要用 DNS-01 或 Origin Certificate，演示场景没必要。证书签好后橙云可随时开。
- 证书 90 天有效，Caddy 到期前自动续；`journalctl -u caddy | grep certificate` 可查签发记录。
- 境外机房（香港、新加坡等）不需要 ICP 备案；如果换成大陆地域，绑域名前必须先备案。
- 不想买域名时可以用 `sslip.io`（`<IP 用横线连起来>.sslip.io` 会解析回该 IP），Caddy 同样能签下证书。

