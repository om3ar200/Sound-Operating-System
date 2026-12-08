"""إشارات الروبوت «ديف» في الواجهة: لو البرنامج شغّال من داخل الواجهة (SOUND_OS_FROM_GUI) يطبع سطراً بصيغة JSON
تلتقطه gui.py وتحوّله لحركة وكلام عند الروبوت (ولا يظهر في سجل الواجهة). خارج الواجهة لا يطبع شيئاً.
الحالات: sleep loading waiting wake listening grace thinking working ask happy sad oops confused cancel"""
import json
import os


def send(mood: str, text: str = "", sub: str = "") -> None:
    if os.environ.get("SOUND_OS_FROM_GUI"):
        print("🤖 " + json.dumps({"m": mood, "t": text, "s": sub}, ensure_ascii=False), flush=True)


def send_beep(kind: str) -> None:
    """ديف بيصفّر: يُرسَل مع كل صفارة (من wake_word.beep) قبل تشغيلها، فيتحرك ديف كأن الصفارة خارجة منه."""
    if os.environ.get("SOUND_OS_FROM_GUI"):
        print("🤖 " + json.dumps({"b": kind}), flush=True)
