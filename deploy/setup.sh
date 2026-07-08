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
mkdir -p ~/earthquake-eew
cd ~/earthquake-eew

# 3. 克隆仓库（如果尚未存在）
if [ ! -d ".git" ]; then
    git clone https://github.com/lllllyccc/earthquake-eew.git .
else
    git pull origin main
fi

# 4. 安装 Python 依赖
echo ">>> 安装 Python 依赖..."
pip install -r requirements.txt

# 5. 创建配置目录
mkdir -p ~/earthquake-eew

# 6. 安装 systemd 服务
echo ">>> 安装 systemd 服务..."
sudo cp deploy/earthquake-eew.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable earthquake-eew
sudo systemctl start earthquake-eew

echo "=== 部署完成 ==="
echo "服务状态: sudo systemctl status earthquake-eew"
echo "查看日志: journalctl -u earthquake-eew -f"
echo "控制面板: http://$(hostname -I | awk '{print $1}'):8090"
