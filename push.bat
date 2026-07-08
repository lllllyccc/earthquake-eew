@echo off
cd /d "%~dp0"

echo [1/3] git add .
git add .

echo [2/3] git commit
git commit -m "update"

echo [3/3] git push
git push origin main

echo.
echo === done ===
pause
