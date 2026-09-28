@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem 白名单提交：只 add 源码/文档/部署脚本，避免把本地杂物（备份、会话记录、
rem vendored 仓库、运行时数据）一并提交入库。新增需发布的文件请加到列表。
set FILES=monitor.py ws_server.py status_reporter.py usgs_mechanism.py station_obs.py intensity_engine.py auth.py db.py account_api.py urlguard.py source_fusion.py tests tools web deploy data docs/compose docs/history requirements.txt README.md README_CN.md DEPLOY.md DEPLOY_CN.md .gitignore engine_config.json.example push.bat

echo [1/4] git add (白名单)
git add %FILES%

echo [2/4] 检查是否有变更
git diff --cached --quiet
if %errorlevel%==0 (
    echo 没有可提交的变更，跳过 commit/push
    goto :end
)

echo [3/4] git commit（用当日日期+变更文件数生成信息）
for /f %%i in ('git diff --cached --numstat ^| find /c /v ""') do set NCHG=%%i
git commit -m "update %date:~0,10% (%NCHG% files)"
if %errorlevel% neq 0 (
    echo 提交失败，请检查
    goto :end
)

echo [4/4] git push
git push origin main
if %errorlevel% neq 0 (
    echo 推送失败：本地可能落后远端，请先 git pull --rebase
    goto :end
)

:end
endlocal
