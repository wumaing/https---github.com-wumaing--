@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在打包，约需 1-2 分钟...
"D:\a\Python\python.exe" -m PyInstaller --noconfirm --onefile --noconsole --name "游戏助手" --collect-all customtkinter --distpath . --workpath build --specpath build app.py
echo.
echo 完成，产物：游戏助手.exe
pause
