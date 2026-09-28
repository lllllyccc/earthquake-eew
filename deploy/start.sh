#!/bin/bash
PORT=8090

PID=$(lsof -ti :$PORT 2>/dev/null)
if [ -n "$PID" ]; then
    echo "[start.sh] 端口 $PORT 被进程 $PID 占用，正在终止..."
    kill -9 $PID 2>/dev/null
    sleep 1
fi

exec /home/ubuntu/earthquake-eew/venv/bin/python -m uvicorn monitor:app --host 0.0.0.0 --port $PORT
# 入口固定为 monitor:app（多租户+鉴权）。禁止改为 monitor_server:app（已删除的无鉴权遗留入口）。
