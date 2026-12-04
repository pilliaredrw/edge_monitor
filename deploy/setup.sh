#!/usr/bin/env bash
# Edge Monitor 演示机初始化脚本（Ubuntu 24.04 / Debian 12）
# 用法：bash setup.sh [nginx配置文件路径]
#   缺省使用脚本同目录的 nginx.edge-monitor.conf
# 说明：幂等，可重复执行；只装 Docker + Nginx 并铺好目录与站点配置。
set -euo pipefail

CONF_SRC="${1:-$(cd "$(dirname "$0")" && pwd)/nginx.edge-monitor.conf}"
if [ ! -f "$CONF_SRC" ]; then
  echo "找不到 nginx 配置：$CONF_SRC" >&2
  exit 1
fi

if [ "$(id -u)" -ne 0 ]; then
  echo "请用 root 运行（ssh root@<IP>）" >&2
  exit 1
fi

echo "==> 安装 Docker 与 Nginx"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y --no-install-recommends docker.io nginx ca-certificates curl

systemctl enable --now docker
systemctl enable --now nginx

echo "==> 创建目录"
mkdir -p /opt/edge_manager /var/www/edge_monitor

echo "==> 安装 Nginx 站点（监听 8080，/api 反代 127.0.0.1:9000）"
install -m 644 "$CONF_SRC" /etc/nginx/sites-available/edge-monitor.conf
ln -sf /etc/nginx/sites-available/edge-monitor.conf /etc/nginx/sites-enabled/edge-monitor.conf
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx

echo
echo "==> 完成"
docker --version
nginx -v
echo
echo "下一步："
echo "  1) 在 /opt/edge_manager 放 config.yaml 与 .env（chmod 600 .env）"
echo "  2) cd /opt/edge_manager && docker build -t edge-aggregator ."
echo "  3) docker run -d --name edge-aggregator-run --restart unless-stopped \\"
echo "       -p 127.0.0.1:9000:9000 --env-file .env \\"
echo "       -v /opt/edge_manager/config.yaml:/app/config.yaml edge-aggregator"
echo "  4) 别忘了在云控制台防火墙放行 TCP 8080"
