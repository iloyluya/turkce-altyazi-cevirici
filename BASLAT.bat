@echo off
setlocal
title Turkce Altyazi Cevirici

rem === Tasinabilir surum - hicbir kurulum gerektirmez ===
set "HERE=%~dp0"
set "PY=%HERE%python\python.exe"

set "PATH=%HERE%ffmpeg;%HERE%python;%PATH%"
set "PYTHONNOUSERSITE=1"

rem Model / veri klasorleri paketin icine yonlendirilir (cevrimdisi calisir)
set "ALTYAZI_DATA_DIR=%HERE%models\argos"
set "HF_HOME=%HERE%models\hf"
set "HF_HUB_OFFLINE=1"
set "TRANSFORMERS_OFFLINE=1"
set "ARGOS_CHUNK_TYPE=MINISBD"
set "ARGOS_DEVICE_TYPE=cpu"

cd /d "%HERE%app"

echo.
echo   Turkce Altyazi Cevirici baslatiliyor...
echo   Bos port bulunup tarayici otomatik acilacak.
echo   Kapatmak icin bu pencereyi kapatin.
echo.

"%PY%" run_web.py

echo.
echo   Sunucu durdu. Cikmak icin bir tusa basin.
pause >nul
