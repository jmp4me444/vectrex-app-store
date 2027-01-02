#!/usr/bin/env bash
# VecPi 1-Click Setup Helper for macOS & Linux
clear
echo "============================================================"
echo "  VecPi 1-Click Setup Helper (macOS / Linux)"
echo "============================================================"
echo ""
read -rp "Enter Pi hostname or IP [press Enter for vecpi.local]: " PIHOST
PIHOST="${PIHOST:-vecpi.local}"
read -rp "Enter your Pi username (set in Pi Imager, e.g. pi): " PIUSER
PIUSER="${PIUSER:-pi}"

open_url() {
  if command -v open >/dev/null 2>&1; then
    open "$1"
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$1" >/dev/null 2>&1 &
  else
    echo "Open in your browser: $1"
  fi
}

while true; do
  echo ""
  echo "Choose an action for ${PIUSER}@${PIHOST}:"
  echo "  [1] Step 3 - Enable USB Serial Gadget Mode (/dev/ttyGS0) + Reboot"
  echo "  [2] Step 5 - Install VecPi Dashboard, Bridge & Bluetooth Audio"
  echo "  [3] Open http://${PIHOST} in Browser"
  echo "  [4] Safe Shutdown Pi"
  echo "  [5] Exit"
  echo ""
  read -rp "Select 1-5: " CH

  case "$CH" in
    1)
      echo "Running Step 3 on ${PIUSER}@${PIHOST}..."
      ssh -t "${PIUSER}@${PIHOST}" "curl -sSL https://jmp4me444.github.io/vectrex-app-store/setup_usb_gadget.sh | bash"
      echo ""
      echo "Wait ~45 seconds for your Pi to reboot, then run Option [2]!"
      ;;
    2)
      echo "Installing VecPi Dashboard & Bridge on ${PIUSER}@${PIHOST}..."
      ssh -t "${PIUSER}@${PIHOST}" "curl -sSL https://jmp4me444.github.io/vectrex-app-store/install_vecpi.sh | bash"
      echo ""
      echo "Done! Opening http://${PIHOST} ..."
      open_url "http://${PIHOST}"
      ;;
    3)
      open_url "http://${PIHOST}"
      ;;
    4)
      echo "Safely shutting down ${PIUSER}@${PIHOST}..."
      ssh -t "${PIUSER}@${PIHOST}" "sudo shutdown -h now"
      echo "Wait ~15 seconds until the green LED turns off before unplugging power."
      ;;
    5)
      exit 0
      ;;
  esac
done
