@echo off
cd /d "%~dp0"
where py >nul 2>nul && (py kex_trader.py & goto end)
where python >nul 2>nul && (python kex_trader.py & goto end)
echo KEX-FTP Trader needs Python. Get it from https://www.python.org/downloads/ and tick "Add to PATH".
:end
pause
