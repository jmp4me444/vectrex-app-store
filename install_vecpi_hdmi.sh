#!/usr/bin/env bash
# install_vecpi_hdmi.sh — Optional 1-line installer for VecPi 1080p HDMI TV Mirror (PiEarth & PiDrive)
set -e

BASE_DIR="/opt/vecpi"
if [ -f "/home/$USER/vecpi_dash.py" ]; then
  BASE_DIR="/home/$USER"
fi

echo "==> Installing lightweight SDL2/Pygame for /dev/fb0 HDMI mirror..."
sudo apt-get update -qq
sudo apt-get install -y -qq python3-pygame

echo "==> Downloading vecpi_hdmi.py into $BASE_DIR..."
sudo mkdir -p "$BASE_DIR"
sudo curl -fsSL "https://jmp4me444.github.io/vectrex-app-store/vecpi_hdmi.py" -o "$BASE_DIR/vecpi_hdmi.py"
sudo chmod +x "$BASE_DIR/vecpi_hdmi.py"

echo "==> Creating and enabling vecpi-hdmi.service..."
cat << EOF | sudo tee /etc/systemd/system/vecpi-hdmi.service > /dev/null
[Unit]
Description=VecPi Lightweight HDMI Kiosk Mirror (PiEarth & PiDrive)
After=vecpi-dash.service

[Service]
Type=simple
User=root
Environment=SDL_VIDEODRIVER=dummy
Environment=SDL_AUDIODRIVER=dummy
ExecStart=/usr/bin/python3 $BASE_DIR/vecpi_hdmi.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now vecpi-hdmi.service
echo "==> Done! Plug in a Mini-HDMI cable to your TV and reboot (or launch PiEarth / PiDrive)."
