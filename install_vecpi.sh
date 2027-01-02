#!/usr/bin/env bash
set -e
echo "=== Installing VecPi Dashboard, UVMC2 Bridge & Windows Drop Share ==="
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-serial python3-websockets python3-cryptography espeak-ng alsa-utils bluez-alsa-utils mpg123 ffmpeg python3-opencv python3-numpy samba curl
sudo curl -fsSL https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp -o /usr/local/bin/yt-dlp && sudo chmod a+rx /usr/local/bin/yt-dlp || true
sudo systemctl enable --now bluealsa 2>/dev/null || true

sudo mkdir -p /opt/vecpi /srv/vectrex
sudo chmod 777 /srv/vectrex

sudo curl -fsSL https://jmp4me444.github.io/vectrex-app-store/vecpi_dash.py -o /opt/vecpi/vecpi_dash.py
sudo curl -fsSL https://jmp4me444.github.io/vectrex-app-store/vecpi_drive.py -o /opt/vecpi/vecpi_drive.py
sudo curl -fsSL https://jmp4me444.github.io/vectrex-app-store/vecpi_earth.py -o /opt/vecpi/vecpi_earth.py
sudo curl -fsSL https://jmp4me444.github.io/vectrex-app-store/vecpi_scope.py -o /opt/vecpi/vecpi_scope.py
sudo curl -fsSL https://jmp4me444.github.io/vectrex-app-store/vecpi_sky.py -o /opt/vecpi/vecpi_sky.py
sudo curl -fsSL https://jmp4me444.github.io/vectrex-app-store/vecpi_space.py -o /opt/vecpi/vecpi_space.py
sudo curl -fsSL https://jmp4me444.github.io/vectrex-app-store/vecpi_maker.py -o /opt/vecpi/vecpi_maker.py
sudo curl -fsSL https://jmp4me444.github.io/vectrex-app-store/vecpi_tv.py -o /opt/vecpi/vecpi_tv.py
sudo chmod +x /opt/vecpi/vecpi_dash.py /opt/vecpi/vecpi_drive.py

# Create Windows File Explorer drop share (\\vecpi.local\vectrex)
if ! id -u vectrex >/dev/null 2>&1; then
  sudo useradd -M -s /sbin/nologin vectrex || true
fi
(echo vectrex; echo vectrex) | sudo smbpasswd -s -a vectrex >/dev/null
sudo smbpasswd -e vectrex >/dev/null
if ! grep -q '^\[vectrex\]' /etc/samba/smb.conf; then
  sudo tee -a /etc/samba/smb.conf >/dev/null <<'SMBEOF'

[vectrex]
   path = /srv/vectrex
   browseable = yes
   writeable = yes
   guest ok = yes
   create mask = 0666
   directory mask = 0777
   force user = vectrex
SMBEOF
fi
sudo chown -R vectrex:vectrex /srv/vectrex
sudo systemctl enable --now smbd
sudo systemctl restart smbd

sudo tee /etc/systemd/system/vecpi-dash.service >/dev/null <<'EOF'
[Unit]
Description=VecPi Web Dashboard and UVMC2 USB Serial Bridge
After=network-online.target

[Service]
ExecStart=/usr/bin/python3 /opt/vecpi/vecpi_dash.py
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now vecpi-dash.service
echo ""
echo "=== VecPi Installed & Running! ==="
echo "Web Dashboard:   http://vecpi.local"
echo "Windows Share:   \\vecpi.local\vectrex  (user: vectrex / pass: vectrex)"
