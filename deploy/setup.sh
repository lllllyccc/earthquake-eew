#!/bin/bash
# 首次部署脚本 — 在服务器上运行一次

set -e

echo "=== 地震预警系统 — 首次部署 ==="

# 1. 安装系统依赖
echo ">>> 安装系统依赖..."
sudo apt update -qq
sudo apt install -y python3-pip python3-venv

# 2. 创建项目目录
echo ">>> 初始化项目目录..."
mkdir -p /home/ubuntu/earthquake-eew
cd /home/ubuntu/earthquake-eew

# 3. 克隆仓库（如果尚未存在）
if [ ! -d ".git" ]; then
    git clone https://github.com/lllllyccc/earthquake-eew.git .
else
    git pull origin main
fi

# 4. 创建虚拟环境并安装依赖
echo ">>> 创建虚拟环境..."
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# 5. 创建配置目录
mkdir -p ~/earthquake-eew

# 6. 安装 systemd 服务
echo ">>> 安装 systemd 服务..."
sudo cp deploy/earthquake-eew.service /etc/systemd/system/
sudo cp deploy/ws-server.service /etc/systemd/system/
sudo cp deploy/status-reporter.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable earthquake-eew ws-server status-reporter
sudo systemctl start earthquake-eew
sudo systemctl start ws-server
sudo systemctl start status-reporter

echo "=== 部署完成 ==="
echo "预警服务: sudo systemctl status earthquake-eew"
echo "数据采集: sudo systemctl status ws-server"
echo "健康检测: sudo systemctl status status-reporter"
echo "查看日志: journalctl -u earthquake-eew -f"
echo "控制面板: http://$(hostname -I | awk '{print $1}'):8090"
