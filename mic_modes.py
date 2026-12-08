"""mic_modes.py: أوضاع حساسية المايك (مثلاً «المترو» و«الجامعة»): اسم + مستوى إدخال المايك بالنسبة المئوية.

    list_modes()                 ← [{"name": "المترو", "volume": 25}, ...]
    add_mode("المترو", 25)       ← يضيف (أو يعدّل مستوى وضع موجود)
    apply_mode("المترو")         ← يضبط مايك النظام على مستوى الوضع (wpctl) ويرجع (نجح؟، رسالة، النسبة)
    delete_mode("المترو")

تُحفظ في ~/.config/sound_os/mic_modes.json (بجانب ملف البصمة، فلا تضيع عند إعادة فك مجلد المشروع).
تفعيل الوضع بالصوت: تقول اسمه وأنت بانتظار «ساوند»، بعد تسجيل نطق الاسم مرة واحدة (python main.py --enroll-modes
أو من تبويب «تسجيل البصمة» في الواجهة). عند التفعيل يطلع صوت «mode» (صفارتان بنفس جهارة صفارة ساوند).

الحدّان الأدنى والأعلى (LEVEL_VOL_MIN/MAX) في final_code.py يخصّان الضبط التلقائي بعد فحص المايك فقط؛
أما الوضع فهو اختيارك الصريح، فيُطبَّق كما كتبته (من 1% إلى 100%).
"""
import json
import os
import re
import shutil
import subprocess

_CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config"), "sound_os")
MODES_FILE = os.path.join(_CONFIG_DIR, "mic_modes.json")
FINGERPRINT_FILE = os.path.join(_CONFIG_DIR, "wake_templates.json")  # نفس ملف البصمة في wake_word.py
LEGACY_FINGERPRINT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wake_templates.json")
SOURCE = "@DEFAULT_AUDIO_SOURCE@"
MAX_MODES = 12
KIND_PREFIX = "mode:"
# كلمات محجوزة لا يصحّ أن يكون اسم وضع مثلها (تتعارض مع كلمات البرنامج الصوتية)
RESERVED = {"ساوند", "sound", "الغاء", "إلغاء", "الغاء", "تسجيل", "حساسية", "حساسيه", "up", "down", "جديد"}

# أوضاع البداية (أمثلة): عدّل أرقامها من الواجهة بعد تجربتها واختبار المايك في مكانها
DEFAULT_MODES = [{"name": "المترو", "volume": 25}, {"name": "الجامعة", "volume": 35}]


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip())


def _key(name: str) -> str:
    return _norm(name).casefold()


def _write(modes: list) -> None:
    os.makedirs(_CONFIG_DIR, exist_ok=True)
    with open(MODES_FILE, "w", encoding="utf-8") as f:
        json.dump({"modes": modes}, f, ensure_ascii=False, indent=2)


def list_modes() -> list:
    """الأوضاع المحفوظة. أول مرة (لا ملف بعد) تُنشأ أوضاع البداية."""
    try:
        with open(MODES_FILE, encoding="utf-8") as f:
            raw = json.load(f).get("modes", [])
    except (OSError, ValueError, AttributeError):
        _write(DEFAULT_MODES)
        return [dict(m) for m in DEFAULT_MODES]
    modes = []
    for item in raw if isinstance(raw, list) else []:
        try:
            name, volume = _norm(item["name"]), int(item["volume"])
        except (KeyError, TypeError, ValueError):
            continue
        if name and 1 <= volume <= 100:
            modes.append({"name": name, "volume": volume})
    return modes


def check_name(name: str, modes=None):
    """يرجع رسالة خطأ إن كان الاسم لا يصلح، وإلا None."""
    name = _norm(name)
    if not name:
        return "اكتب اسم الوضع"
    if len(name) > 30:
        return "الاسم طويل: اجعله كلمة أو كلمتين قصيرتين (تنطقه بصوتك للتفعيل)"
    if _key(name) in {_key(r) for r in RESERVED}:
        return f"«{name}» كلمة محجوزة للبرنامج، اختر اسماً آخر"
    return None


def add_mode(name: str, volume) -> dict:
    """يضيف وضعاً، أو يعدّل مستوى وضع بنفس الاسم. يرجع {ok, msg, modes}."""
    name = _norm(name)
    error = check_name(name)
    try:
        volume = int(volume)
    except (TypeError, ValueError):
        error = error or "المستوى لازم يكون رقماً بين 1 و100"
    else:
        if not 1 <= volume <= 100:
            error = error or "المستوى لازم يكون بين 1 و100"
    modes = list_modes()
    if error:
        return {"ok": False, "msg": error, "modes": modes}
    for mode in modes:
        if _key(mode["name"]) == _key(name):
            mode["volume"] = volume
            _write(modes)
            return {"ok": True, "msg": f"تم تعديل وضع «{mode['name']}» إلى {volume}%", "modes": modes}
    if len(modes) >= MAX_MODES:
        return {"ok": False, "msg": f"الحد الأقصى {MAX_MODES} أوضاع: احذف وضعاً أولاً", "modes": modes}
    modes.append({"name": name, "volume": volume})
    _write(modes)
    return {"ok": True, "msg": f"تمت إضافة وضع «{name}» ({volume}%)", "modes": modes}


def delete_mode(name: str) -> dict:
    modes = list_modes()
    kept = [m for m in modes if _key(m["name"]) != _key(name)]
    if len(kept) == len(modes):
        return {"ok": False, "msg": f"مفيش وضع اسمه «{_norm(name)}»", "modes": modes}
    _write(kept)
    return {"ok": True, "msg": f"تم حذف وضع «{_norm(name)}»", "modes": kept}


def find_mode(name: str):
    return next((m for m in list_modes() if _key(m["name"]) == _key(name)), None)


def apply_mode(name: str):
    """يضبط مايك النظام على مستوى الوضع. يرجع (نجح؟، رسالة، النسبة المطبّقة أو None)."""
    mode = find_mode(name)
    if mode is None:
        return False, f"مفيش وضع اسمه «{_norm(name)}»", None
    import mic_control
    ok, detail = mic_control.set_volume(mode["volume"] / 100)  # wpctl وإلا pactl
    if not ok:
        return False, f"تعذّر ضبط المايك: {detail}", None
    return True, f"تم تفعيل وضع «{mode['name']}»: المايك على {mode['volume']}%", mode["volume"]


# ───────────────────────── ربط الأوضاع بالكلمات الصوتية ─────────────────────────
def voice_words() -> dict:
    """{نوع الكلمة الصوتية: الاسم} لكل وضع، مثل {"mode:المترو": "المترو"}. kind هو مفتاح الكاشف في ملف البصمة."""
    return {KIND_PREFIX + m["name"]: m["name"] for m in list_modes()}


def mode_of(kind: str):
    """اسم الوضع من مفتاح الكاشف (أو None إن لم يكن مفتاح وضع)."""
    return kind[len(KIND_PREFIX):] if kind.startswith(KIND_PREFIX) else None


def enrolled_kinds() -> set:
    """مفاتيح الأوضاع التي سُجّل نطقها فعلاً في ملف البصمة (قراءة الملف مباشرة دون تحميل Whisper)."""
    for path in (FINGERPRINT_FILE, LEGACY_FINGERPRINT_FILE):
        try:
            with open(path, encoding="utf-8") as f:
                extras = json.load(f).get("extras") or {}
        except (OSError, ValueError, AttributeError):
            continue
        return {k for k in extras if k.startswith(KIND_PREFIX)}
    return set()


def status() -> list:
    """الأوضاع مع حالة تسجيل نطقها: [{name, volume, enrolled}] (للواجهة)."""
    done = enrolled_kinds()
    return [{**m, "enrolled": (KIND_PREFIX + m["name"]) in done} for m in list_modes()]
