@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 使用清华镜像安装依赖...
python -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
echo.
echo 安装完成，可以双击 run.bat 启动
pause
