# 地震预警系统 - 部署说明

## 服务器信息

- 用户: `ubuntu`
- 路径: `/home/ubuntu/earthquake-eew`
- Python 虚拟环境: `/home/ubuntu/earthquake-eew/venv/`
- 端口: `8090`

## 依赖管理

服务器使用 venv 隔离环境。新增依赖时：

1. 先加到 `requirements.txt`
2. 本地安装: `pip install xxx`
3. 服务器安装: `source venv/bin/activate && pip install xxx`
4. 推送代码后 GitHub Actions 会自动 `pip install -r requirements.txt`

## systemd 服务

服务文件位于 `deploy/` 目录：

- `earthquake-eew.service` — 主预警服务
- `status-reporter.service` — 定时状态推送（每4小时）

常用命令：

```bash
# 查看状态
sudo systemctl status earthquake-eew

# 重启服务
sudo systemctl restart earthquake-eew

# 查看日志
journalctl -u earthquake-eew -f
```

## GitHub Actions 自动部署

push 到 main 分支后自动执行：

1. SSH 到服务器
2. `git pull origin main`
3. 安装依赖
4. 更新 systemd 服务文件
5. 重启服务

需要配置的 Secrets：

| Secret | 说明 |
|--------|------|
| `SERVER_HOST` | 服务器 IP |
| `SERVER_USER` | SSH 用户名 (ubuntu) |
| `SERVER_SSH_KEY` | SSH 私钥 |

## 注意事项

- 端口 8090 上只能有一个 uvicorn 进程，如有旧进程需先 `sudo kill <PID>`
- WebSocket 地址: `wss://ws-api.wolfx.jp/all_eew`，接收所有 EEW 源（不限 cenc_eew）
- 配置文件 `config.json` 已 gitignore，不随代码同步，需在服务器上单独维护
