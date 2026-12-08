#!/bin/bash
# يجعل Sound OS يشغّل main.py تلقائياً.
#   ./install_autostart.sh          يبدأ مع دخولك للجلسة (مع الدخول التلقائي = مع تشغيل الجهاز) ويستطيع فتح firefox بالصوت
#   ./install_autostart.sh --boot   يبدأ مع إقلاع النظام نفسه حتى قبل تسجيل الدخول (يطلب sudo مرة لتفعيل linger)
set -e
DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
chmod +x "$DIR/run_main.sh"

UNIT_DIR="$HOME/.config/systemd/user"
UNIT="$UNIT_DIR/sound-os.service"
mkdir -p "$UNIT_DIR"

if [ "$1" = "--boot" ]; then
    WANTED="default.target"
    AFTER="pipewire.service wireplumber.service pipewire-pulse.service"
else
    WANTED="graphical-session.target"
    AFTER="graphical-session.target pipewire.service wireplumber.service pipewire-pulse.service"
fi

cat > "$UNIT" <<UNITEOF
[Unit]
Description=Sound OS voice assistant (main.py)
After=$AFTER
Wants=pipewire.service wireplumber.service

[Service]
Type=simple
ExecStart=/bin/bash "$DIR/run_main.sh"
WorkingDirectory=$DIR
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=5
# عند الإيقاف نوقف main.py وحده بـ Ctrl+C ولا نقتل البرامج التي فتحها بالصوت (firefox مثلاً)
KillMode=process
KillSignal=SIGINT
TimeoutStopSec=10

[Install]
WantedBy=$WANTED
UNITEOF

systemctl --user daemon-reload
if [ "$1" = "--boot" ]; then
    sudo loginctl enable-linger "$USER"
    systemctl --user disable sound-os.service >/dev/null 2>&1 || true
fi
systemctl --user enable sound-os.service
systemctl --user restart sound-os.service

echo "✅ تم. Sound OS يشغّل main.py الآن وسيشتغل تلقائياً ($WANTED)."
echo "   الحالة:     systemctl --user status sound-os"
echo "   السجل:      journalctl --user -u sound-os -f"
echo "   إيقاف مؤقت: systemctl --user stop sound-os"
echo "   إلغاء:      ./uninstall_autostart.sh"
