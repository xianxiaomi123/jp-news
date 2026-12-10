@echo off
rem 启动 jp-news 网页版（默认 http://127.0.0.1:8765）
rem 换端口：run_web.bat 8800
chcp 65001 >nul
setlocal
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"

rem 依次找：PATH 里的 python → py -3 → DeepSeek Harness 自带的 python。
rem 商店版 python.exe 是占位程序，where 能查到但跑不起来，所以必须真执行一次。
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
  echo [失败] 没找到可用的 python。请安装 Python 3.11+，或把本文件开头改成 python.exe 的完整路径。
  pause
  exit /b 1
)

set PORT=8765
if not "%~1"=="" set PORT=%~1

echo 启动命令：%RUN% webapp.py --port %PORT%
%RUN% webapp.py --port %PORT% --open
if errorlevel 1 (
  echo.
  echo [失败] 启动失败。先跑一次环境体检：
  echo   %RUN% doctor.py
  pause
)
endlocal
