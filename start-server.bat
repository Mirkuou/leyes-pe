@echo off
rem Abre el chat en http://127.0.0.1:8000/ (el modelo tarda unos 15 s en cargar)
cd /d "%~dp0"
echo Arrancando leyes-pe... el chat estara en http://127.0.0.1:8000/
echo (entrar pide cuenta de Google; sin GOOGLE_CLIENT_ID en .env la propia
echo  pantalla de acceso dice que falta y donde esta la guia: docs\GOOGLE-LOGIN.md)
.venv\Scripts\python.exe -m uvicorn leyes_pe.api.app:real_app --factory --host 127.0.0.1 --port 8000
pause
