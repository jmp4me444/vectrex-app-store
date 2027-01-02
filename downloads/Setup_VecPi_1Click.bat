@echo off
title VecPi 1-Click Setup Helper (Windows)
color 0B
echo ============================================================
echo   VecPi 1-Click Setup Helper (Raspberry Pi Zero 2 W)
echo ============================================================
echo.
set /p PIHOST="Enter Pi hostname or IP [press Enter for vecpi.local]: "
if "%PIHOST%"=="" set PIHOST=vecpi.local
set /p PIUSER="Enter your Pi username (set in Pi Imager, e.g. pi): "
if "%PIUSER%"=="" set PIUSER=pi

:MENU
echo.
echo Choose an action for %PIUSER%@%PIHOST%:
echo   [1] Step 3 - Enable USB Serial Gadget Mode (/dev/ttyGS0) + Reboot
echo   [2] Step 5 - Install VecPi Dashboard, Bridge & Bluetooth Audio
echo   [3] Open http://%PIHOST% in Browser
echo   [4] Safe Shutdown Pi
echo   [5] Exit
echo.
set /p CH="Select 1-5: "

if "%CH%"=="1" (
  echo Running Step 3 on %PIUSER%@%PIHOST%...
  ssh -t %PIUSER%@%PIHOST% "curl -sSL https://jmp4me444.github.io/vectrex-app-store/setup_usb_gadget.sh | bash"
  echo.
  echo Wait ~45 seconds for your Pi to reboot, then run Option [2]!
  pause
  goto MENU
)
if "%CH%"=="2" (
  echo Installing VecPi Dashboard & Bridge on %PIUSER%@%PIHOST%...
  ssh -t %PIUSER%@%PIHOST% "curl -sSL https://jmp4me444.github.io/vectrex-app-store/install_vecpi.sh | bash"
  echo.
  echo Done! Opening http://%PIHOST% ...
  start http://%PIHOST%
  pause
  goto MENU
)
if "%CH%"=="3" (
  start http://%PIHOST%
  goto MENU
)
if "%CH%"=="4" (
  echo Safely shutting down %PIUSER%@%PIHOST%...
  ssh -t %PIUSER%@%PIHOST% "sudo shutdown -h now"
  echo Wait ~15 seconds until the green LED turns off before unplugging power.
  pause
  goto MENU
)
if "%CH%"=="5" exit /b 0
goto MENU
