@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo Primera ejecucion: preparando el entorno, espera un momento...
    py -3 -m venv .venv || goto :error
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :error
)

start "" ".venv\Scripts\pythonw.exe" "%~dp0sonos_stream.py"
exit /b 0

:error
echo.
echo Hubo un problema instalando los componentes. Verifica que Python 3 este instalado
echo (https://www.python.org/downloads/) y vuelve a intentarlo.
pause
exit /b 1
