#!/bin/bash
# تشغيل واجهة Sound OS: يفعّل الـ venv لو لقيه، ثم يشغّل gui.py
cd "$(dirname "$0")" || exit 1

for v in venv ../venv ../../venv; do
    if [ -f "$v/bin/activate" ]; then
        source "$v/bin/activate"
        break
    fi
done

PY=python
command -v python >/dev/null 2>&1 || PY=python3

"$PY" gui.py "$@"
status=$?

if [ $status -ne 0 ] && [ $status -ne 130 ] && command -v zenity >/dev/null 2>&1; then
    zenity --error --title="Sound OS" --text="تعذّر تشغيل الواجهة (كود $status).\nشغّل ./gui.sh من التيرمنال لرؤية السبب."
fi
exit $status
