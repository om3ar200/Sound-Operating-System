#!/bin/bash
# يشغّل main.py مباشرة (كلمة التنبيه ← أمرك ← تنفيذ). هو ما يستدعيه التشغيل التلقائي (install_autostart.sh)،
# وتقدر تشغّله يدوياً أيضاً:  ./run_main.sh
cd "$(dirname "$(readlink -f "$0")")" || exit 1

for v in venv ../venv ../../venv; do
    if [ -f "$v/bin/activate" ]; then
        source "$v/bin/activate"
        break
    fi
done

PY=python
command -v python >/dev/null 2>&1 || PY=python3

# بيئة الجلسة الرسومية (لفتح firefox وغيره بالصوت) إن كانت متاحة في systemd
for var in DISPLAY WAYLAND_DISPLAY XAUTHORITY; do
    if [ -z "${!var}" ]; then
        value=$(systemctl --user show-environment 2>/dev/null | sed -n "s/^$var=//p")
        [ -n "$value" ] && export "$var=$value"
    fi
done

# عند إقلاع النظام قد يتأخر Ollama: ننتظره حتى دقيقتين (لو لم يجهز يخرج main.py بخطأ وتعيده الخدمة تلقائياً)
if [ -z "$OLLAMA_HOST" ]; then
    for _ in $(seq 1 60); do
        (exec 3<>/dev/tcp/127.0.0.1/11434) 2>/dev/null && break
        sleep 2
    done
fi

exec "$PY" -u main.py "$@"
