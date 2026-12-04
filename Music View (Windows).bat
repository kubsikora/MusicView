@echo off
rem Music View - uruchamianie na Windows (kliknij dwukrotnie)
cd /d "%~dp0"
title Music View

set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul && set "PY=python"
if not defined PY goto nopython

if not exist ".venv\Scripts\pythonw.exe" (
    echo Pierwsze uruchomienie: przygotowuje Music View, to potrwa okolo minuty...
    %PY% -m venv .venv || goto fail
)
fc /b requirements.txt ".venv\installed.txt" >nul 2>nul
if errorlevel 1 (
    echo Instaluje potrzebne biblioteki...
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto fail
    copy /y requirements.txt ".venv\installed.txt" >nul
)
start "" ".venv\Scripts\pythonw.exe" musicview.py %*
exit /b 0

:nopython
echo.
echo  Music View potrzebuje Pythona 3 (darmowy).
echo.
echo  1. Za chwile otworzy sie strona python.org - kliknij "Download Python".
echo  2. W instalatorze KONIECZNIE zaznacz "Add python.exe to PATH", potem "Install Now".
echo  3. Po instalacji kliknij ponownie ten plik.
echo.
start "" "https://www.python.org/downloads/windows/"
pause
exit /b 1

:fail
echo.
echo  Cos poszlo nie tak przy instalacji. Sprawdz polaczenie z internetem i sprobuj ponownie.
echo  Jesli problem wraca, usun folder .venv obok tego pliku i uruchom jeszcze raz.
pause
exit /b 1
