#!/bin/bash
# يلغي التشغيل التلقائي ويوقف الخدمة (ولا يمسح أي ملف من المشروع)
systemctl --user disable --now sound-os.service 2>/dev/null
rm -f "$HOME/.config/systemd/user/sound-os.service"
systemctl --user daemon-reload
if loginctl show-user "$USER" 2>/dev/null | grep -q "Linger=yes"; then
    echo "ملاحظة: خيار البدء قبل تسجيل الدخول (linger) ما زال مفعّلاً. لإلغائه:  sudo loginctl disable-linger $USER"
fi
echo "✅ تم إلغاء التشغيل التلقائي."
