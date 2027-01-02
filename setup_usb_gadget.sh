#!/usr/bin/env bash
set -e
echo "=== VecPi Step 3: Enabling USB Serial Gadget Mode (/dev/ttyGS0) ==="

CFG="/boot/firmware/config.txt"
CMD="/boot/firmware/cmdline.txt"
[ -f "$CFG" ] || CFG="/boot/config.txt"
[ -f "$CMD" ] || CMD="/boot/cmdline.txt"

if ! grep -q "dtoverlay=dwc2,dr_mode=peripheral" "$CFG"; then
  echo "dtoverlay=dwc2,dr_mode=peripheral" | sudo tee -a "$CFG" >/dev/null
  echo "[OK] Added dtoverlay=dwc2,dr_mode=peripheral to $CFG"
else
  echo "[OK] $CFG already configured"
fi

if ! grep -q "modules-load=dwc2,g_serial" "$CMD"; then
  sudo sed -i "s/rootwait/rootwait modules-load=dwc2,g_serial/" "$CMD"
  echo "[OK] Added modules-load=dwc2,g_serial to $CMD"
else
  echo "[OK] $CMD already configured"
fi

sudo usermod -aG dialout "$USER" || true
echo ""
echo "=== USB Serial Gadget configured! Rebooting Pi in 3 seconds... ==="
sleep 3
sudo reboot
