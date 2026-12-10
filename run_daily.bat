@echo off
rem 每日跑一次：抓 NHK Easy 最新 2 篇 -> 生成报告 -> 用默认浏览器打开
rem 用法：run_daily.bat            生成报告
rem       run_daily.bat --count 3  改篇数
chcp 65001 >nul
setlocal
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"

set "RUN="
python -c "import sys" >nul 2>nul
if not errorlevel 1 set RUN=python
if not defined RUN (
  py -3 -c "import sys" >nul 2>nul
  if not errorlevel 1 set RUN=py -3
)
if not defined RUN (
  for /d %%D in ("%USERPROFILE%\.dsh\dsh-runtimes\*") do (
    if exist "%%~D\dependencies\python\python.exe" if not defined RUN set RUN="%%~D\dependencies\python\python.exe"
  )
)
if not defined RUN (
  echo [失败] 没找到可用的 python。请安装 Python 3.11+。
  pause
  exit /b 1
)

%RUN% main.py --count 2 --open %*
if errorlevel 1 (
  echo.
  echo [失败] 检查网络、API key，或先跑一次体检：
  echo   %RUN% doctor.py
  pause
)
endlocal
