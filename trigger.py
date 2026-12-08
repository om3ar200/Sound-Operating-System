#!/usr/bin/env python3
"""trigger.py KIND: يبعت أمراً للمساعد (main.py) زي ما لو قلته بصوتك. بيتربط باختصار كيبورد في إعدادات النظام.

    python3 trigger.py wake        # زي «ساوند»
    python3 trigger.py up          # زي «up»
    python3 trigger.py level       # زي «حساسية»
    python3 trigger.py "mode:المترو"
الأنواع: wake up down level enroll enroll_new gui speech cancel  وأوضاع المايك mode:الاسم
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shortcuts  # noqa: E402

if len(sys.argv) != 2 or not shortcuts.known_kind(sys.argv[1]):
    print(__doc__)
    sys.exit(2)
ok, message = shortcuts.send_trigger(sys.argv[1])
print(("✅ " if ok else "❌ ") + message)
sys.exit(0 if ok else 1)
