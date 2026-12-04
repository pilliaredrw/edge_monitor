# 安全说明

## 1. 历史提交去敏（2026-12-04）

v2 之前的历史提交中存在两类敏感信息，已在本地用
[git-filter-repo](https://github.com/newren/git-filter-repo) 重写**全部 8 个提交**并强推到
GitHub。

> 为避免二次扩散，本文档**不再重复列出**原始 IP 与密钥的具体值；如需核对，请查阅仓库
> 维护者本机保存的替换表（不在仓库内）。

| 类型 | 处理方式 |
| --- | --- |
| 两台 VPS 的公网 IP | 替换为 RFC 5737 文档地址段（`198.51.100.0/24`） |
| 一处示例密钥 | 替换为 `REDACTED-SECRET` 占位符 |

重写方式（替换表请自行保管，勿入库）：

```bash
# 1. 先备份（bundle 含重写前全部历史）
git bundle create ../edge_monitor-full.bundle --all

# 2. 准备替换表（一行一条：旧值==>新值）
#    切勿把替换表提交到仓库
git filter-repo --force --replace-text ../replacements.txt

# 3. 重写后重新绑定远端并强推
git remote add origin https://github.com/<owner>/<repo>.git
git push --force origin main
```

验证：

```bash
# 全历史中不应再出现旧 IP / 旧密钥
git log --all -p | grep -E '<旧IP前缀>|<旧密钥片段>' || echo "clean"
```

> **注意**：历史重写后所有旧提交哈希都变了。如果有人克隆过旧仓库，需要重新 clone；
> GitHub 上的 fork 与 PR 引用（如有）不会自动更新。

## 2. 需要轮换的凭据

以下内容曾以明文出现在历史中，即使现在已去敏，也应按「已泄露」处理，立即轮换：

1. 两台 VPS 上探针的 `AGENT_TOKEN`（旧值已随历史重写被替换）；
2. 若同一 token 曾用于 SSH / 面板登录，一并更换；
3. GitHub Actions Secrets 中的 `AGENT_TOKEN`（更新为新值）。

## 3. 当前安全实践

- `config.yaml` 已被 `.gitignore` 忽略并从索引移除，仓库只保留 `config.example.yaml`；
- 所有密钥通过 `${VAR}` 占位符注入，真实值放在本机 `.env` 或服务器 `/opt/edge_manager/.env`；
- Agent 使用 `hmac.compare_digest` 做常量时间比较，未配置 token 时拒绝对外服务；
- 聚合端 CORS 默认关闭，仅当 `CORS_ORIGINS` 显式设置时开启；
- 建议：所有 Agent 暴露在公网时，前面套 Nginx + TLS，并限制来源 IP 或改用内网隧道。

## 4. 报告问题

发现安全问题请直接开 Issue，或邮件 `pilliaredrw@gmail.com`。请勿在公开 Issue 中附带
真实的 token、IP 或内网拓扑。
