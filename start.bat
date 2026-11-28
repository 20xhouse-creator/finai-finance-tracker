@echo off
title FinAI - Quan ly Tai chinh Thong minh
cd /d "%~dp0"
echo Dang khoi dong FinAI tai http://127.0.0.1:8787 ...
start "" http://127.0.0.1:8787
python server.py 8787
pause
