@echo off
chcp 65001 >nul
title UTRON Garant Bot

set "BOT_ROOT=%~dp0"
if exist "%BOT_ROOT%02_PRIVATE_BOT_DATA\PRIVATE.env" (
    set "BOT_ENV_FILE=%BOT_ROOT%02_PRIVATE_BOT_DATA\PRIVATE.env"
) else if exist "%BOT_ROOT%01_BOT_CODE\.env" (
    set "BOT_ENV_FILE=%BOT_ROOT%01_BOT_CODE\.env"
) else (
    set "BOT_ENV_FILE=%BOT_ROOT%02_PRIVATE_BOT_DATA\PRIVATE.env"
)
cd /d "%BOT_ROOT%01_BOT_CODE"

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 setup_bot.py
    if errorlevel 1 goto error
    py -3 run.py
    goto end
)

where python >nul 2>nul
if %errorlevel%==0 (
    python setup_bot.py
    if errorlevel 1 goto error
    python run.py
    goto end
)

echo.
echo Python не найден. Установите Python 3.11 или новее с сайта python.org.
goto error

:error
echo.
echo Запуск остановлен. Прочитайте README_FIRST.txt и повторите.
pause
exit /b 1

:end
echo.
echo Бот остановлен.
pause
