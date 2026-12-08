"""speak.py: صوت رجل يشرح بعد التنفيذ ماذا فعل الأمر (ويمكن إيقافه وتشغيله).

    from speak import describe, say, is_enabled, set_enabled
    say(describe('mkdir "A"'))      # «تم إنشاء فولدر باسم A»

المهم: الشرح يُبنى من **الأمر نفسه** الذي اعتمده validator ونُفِّذ، لا من نص Whisper (فيه حروف خاطئة أحياناً).
أسماء الملفات والفولدرات تُقرأ كما هي في الأمر، فيعرف المستخدم ما الذي أُنشئ بالضبط.

المحركات بالترتيب (أول ما يتوفر):
  1) Piper بصوت رجل عربي: voices/ar_JO-kareem-medium.onnx   (يثبّته  ./setup_voice.sh)
  2) espeak-ng بصوت رجل عربي (ar+m3): sudo apt install espeak-ng
  3) spd-say
الإعداد (شغّال/متوقف) في speech_settings.json، يقرؤه main.py قبل كل أمر، فتغييره من الواجهة يسري فوراً بلا إعادة تشغيل.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import hashlib
import sound_clock
import tempfile
import wave
from urllib.parse import parse_qs, urlparse

from validator import split_commands

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(HERE, "speech_settings.json")
PIPER_MODELS = [os.path.join(HERE, "voices", name) for name in ("ar_JO-kareem-medium.onnx", "ar_JO-kareem-low.onnx")]
ESPEAK_VOICE = "ar+m3"   # عربي + صوت رجل (m1 إلى m7؛ جرّب m2 أو m4 إن أعجبك أكثر)
ESPEAK_SPEED = 135       # كلمة في الدقيقة (الافتراضي 175، أبطأ = أوضح)
ESPEAK_GAP = 3           # فاصل بين الكلمات (وحدة 10 ملّي ثانية): أعلى = أقل تلاصقاً وأقل «آلية»

# أول جزء من الصوت كان يُقصّ لأن كرت الصوت (PipeWire/PulseAudio) بيصحى من السكون بعد بداية التشغيل بلحظة،
# فنضيف صمتاً قبل الكلام وبعده في ملف الصوت نفسه قبل تشغيله (أي محرك).
SPEECH_LEAD_SECONDS = 0.45
SPEECH_TAIL_SECONDS = 0.25
# إعدادات Piper لكلام أهدأ وأنعم (لو إصدارك ما يعرفها يجرّب بدونها تلقائياً): 1.0 = السرعة الأصلية للصوت
PIPER_EXTRA_ARGS = ["--length-scale", "1.1", "--sentence-silence", "0.3"]

BROWSERS = {"firefox": "فايرفوكس", "google-chrome": "جوجل كروم", "chromium": "كروميوم"}
SITES = {"youtube.com": "يوتيوب", "facebook.com": "فيسبوك", "google.com": "جوجل"}
EXTENSIONS = {"txt": "نصي", "md": "ماركداون", "py": "بايثون", "sh": "سكربت", "pdf": "بي دي إف", "csv": "جداول"}


# ───────────────────────── الإعداد (شغّال / متوقف) ─────────────────────────
def is_enabled() -> bool:
    """الافتراضي: شغّال، إلى أن يوقفه الزر في الواجهة."""
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return bool(json.load(f).get("enabled", True))
    except (OSError, ValueError, AttributeError):
        return True


def set_enabled(value: bool) -> None:
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump({"enabled": bool(value)}, f)


# ───────────────────────── بناء الجملة من الأمر ─────────────────────────
def _speakable(name: str) -> str:
    """اسم ملف/مسار بشكل ينطقه المحرك: _ و - مسافات، والنقطة «نقطة»."""
    name = name.strip().strip("/")
    name = re.sub(r"[_\-]+", " ", name)
    return re.sub(r"\s*\.\s*", " نقطة ", name).strip()


def _split_path(path: str):
    path = path.rstrip("/")
    parent, _, base = path.rpartition("/")
    return parent, base


def _file_phrase(base: str) -> str:
    """«name1.txt» ← «ملف نصي باسم name1»."""
    stem, dot, ext = base.rpartition(".")
    if dot and stem and ext.lower() in EXTENSIONS:
        return f"ملف {EXTENSIONS[ext.lower()]} باسم {_speakable(stem)}"
    return f"ملف باسم {_speakable(base)}"


def _site(hostname: str) -> str:
    host = (hostname or "").lower()
    host = host[4:] if host.startswith("www.") else host
    return SITES.get(host, _speakable(host))


def _open_sentence(url: str, app: str) -> str:
    """جملة فتح رابط: بحث جوجل/يوتيوب يقرأ كلمة البحث، وغيره اسم الموقع."""
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    host = (parsed.hostname or "").lower()
    if host.endswith("duckduckgo.com") and query.get("q", [""])[0].startswith("\\"):  # «افتح أول نتيجة»: \ = اذهب لأول نتيجة
        words = re.sub(r"site:\S+", "", query["q"][0].lstrip("\\")).strip()
        return f"تم فتح أول نتيجة للبحث عن {words}"
    if host.endswith("google.com") and query.get("q"):
        return f"تم البحث في جوجل عن {query['q'][0]}"
    if host.endswith("youtube.com") and query.get("search_query"):
        return f"تم البحث في يوتيوب عن {query['search_query'][0]}"
    return f"تم فتح موقع {_site(host)} في {app}"


def describe_one(command: str) -> str:
    """جملة عربية تشرح أمراً واحداً بعد نجاح تنفيذه. أمر غير معروف ← «تم تنفيذ الأمر X»."""
    try:
        parts = shlex.split(command)
    except ValueError:
        return "تم تنفيذ الأمر"
    if not parts:
        return ""
    name, args = parts[0], parts[1:]
    target = args[0] if args else ""

    if name == "mkdir" and target:
        parent, base = _split_path(target)
        where = f" داخل فولدر {_speakable(parent)}" if parent else ""
        return f"تم إنشاء فولدر باسم {_speakable(base)}{where}"
    if name == "touch" and target:
        parent, base = _split_path(target)
        where = f" داخل فولدر {_speakable(parent)}" if parent else ""
        return f"تم إنشاء {_file_phrase(base)}{where}"
    if name == "rm" and target:
        parent, base = _split_path(target)
        where = f" من فولدر {_speakable(parent)}" if parent else ""
        return f"تم حذف الملف {_speakable(base)}{where}"
    if name == "rmdir" and target:
        parent, base = _split_path(target)
        where = f" من فولدر {_speakable(parent)}" if parent else ""
        return f"تم حذف الفولدر {_speakable(base)}{where}"
    if name == "restore":
        import trash_bin
        info = trash_bin.LAST_RESTORED
        if info.get("name"):
            kind = "الفولدر" if info.get("is_dir") else "الملف"
            return f"تم استرجاع {kind} {_speakable(info['name'])}" + (" باسم جديد" if info.get("renamed") else "")
        return "تم استرجاع آخر حاجة اتمسحت"
    if name in ("cp", "mv") and len(args) >= 2:
        src_parent, src_base = _split_path(args[0])
        dst_parent, dst_base = _split_path(args[1])
        where = f" داخل فولدر {_speakable(dst_parent)}" if dst_parent else ""
        # الوجهة فولدر موجود وفيه المصدر بنفس اسمه ← اتنسخ/اتنقل «جوّا» الفولدر (غير كده هو اسم جديد أو مسار جديد)
        into = os.path.isdir(args[1]) and os.path.lexists(os.path.join(args[1], src_base))
        if name == "cp":
            if into:
                return f"تم نسخ الملف {_speakable(src_base)} إلى فولدر {_speakable(dst_base)}{where}"
            return f"تم نسخ الملف {_speakable(src_base)} إلى {_speakable(dst_base)}{where}"
        if into:
            return f"تم نقل {_speakable(src_base)} إلى فولدر {_speakable(dst_base)}{where}"
        if src_parent == dst_parent:
            return f"تم تغيير اسم {_speakable(src_base)} إلى {_speakable(dst_base)}"
        return f"تم نقل {_speakable(src_base)} إلى {_speakable(dst_base)}{where}"
    if name == "pwd":
        folder = os.path.basename(os.getcwd()) or "الجذر"
        return f"أنت الآن في فولدر {_speakable(folder)}"
    if name == "ls":
        return "تم عرض محتويات الفولدر الحالي على الشاشة"
    if name == "uname":
        return "تم عرض معلومات النظام على الشاشة"
    if name == "wpctl" and args:  # صوت السماعات (المايك ممنوع بالصوت في validator)
        value = args[-1]
        if target == "get-volume":
            return "تم عرض مستوى صوت السماعات على الشاشة"
        if target == "set-mute":
            return {"1": "تم كتم السماعات", "0": "تم تشغيل صوت السماعات"}.get(value, "تم تبديل كتم السماعات")
        match = re.fullmatch(r"(\d+)%([+-]?)", value)
        if target == "set-volume" and match:
            number, sign = match.groups()
            return {"+": f"تم رفع صوت السماعات {number} بالمية", "-": f"تم خفض صوت السماعات {number} بالمية"}.get(
                sign, f"تم ضبط صوت السماعات على {number} بالمية")
    if name == "brightnessctl" and len(args) >= 2 and target == "set":
        match = re.fullmatch(r"(\d+)%([+-]?)", args[1])
        if match:
            number, sign = match.groups()
            return {"+": f"تم زيادة السطوع {number} بالمية", "-": f"تم تقليل السطوع {number} بالمية"}.get(
                sign, f"تم ضبط السطوع على {number} بالمية")
    if name == "loginctl" and target == "lock-session":
        return "تم قفل الشاشة"
    if name == "pkill" and target in BROWSERS:
        return f"تم إغلاق {BROWSERS[target]}"
    if name in BROWSERS:
        if target:
            return _open_sentence(target, BROWSERS[name])
        return f"تم فتح {BROWSERS[name]}"
    if name == "xdg-open" and target:
        return _open_sentence(target, "المتصفح الافتراضي")
    return f"تم تنفيذ الأمر {_speakable(name)}"


def describe(bash_script: str) -> str:
    """شرح طلب كامل (حتى 3 أوامر): جملة لكل أمر، بالترتيب."""
    sentences = [describe_one(command) for command in split_commands(bash_script)]
    return "، ثم ".join(s for s in sentences if s)  # ربط الجمل بنفس النَّفَس بدل جمل مقطّعة


def describe_result(bash_script: str, exit_code: int) -> str:
    """الشرح عند النجاح، أو جملة قصيرة عند الفشل (حتى لا يبقى المستخدم بلا صوت وهو لا يرى الشاشة)."""
    if exit_code == 0:
        return describe(bash_script)
    if exit_code == 127:
        return "البرنامج المطلوب غير مثبت على الجهاز"
    if bash_script.strip() == "restore":
        return "مفيش حاجة اتمسحت أسترجعها"
    return "لم يتم تنفيذ الأمر"


# ───────────────────────── النطق ─────────────────────────
def _player():
    for name in ("paplay", "aplay"):
        path = shutil.which(name)
        if path:
            return [path, "-q"] if name == "aplay" else [path]
    return None


def _pad_wav(path: str, lead: float = SPEECH_LEAD_SECONDS, tail: float = SPEECH_TAIL_SECONDS) -> None:
    """يضيف صمتاً قبل الكلام وبعده في ملف WAV نفسه (يمنع قص أول كلمة وآخرها). أي مشكلة ← يترك الملف كما هو."""
    try:
        with wave.open(path, "rb") as reader:
            params = reader.getparams()
            frames = reader.readframes(reader.getnframes())
        unit = params.nchannels * params.sampwidth

        def silence(seconds):
            return b"\x00" * (int(params.framerate * seconds) * unit)

        with wave.open(path, "wb") as writer:
            writer.setparams(params)
            writer.writeframes(silence(lead) + frames + silence(tail))
    except (OSError, EOFError, wave.Error):
        pass


# الجمل القصيرة (سمعتك، تمام ألغيت...) بتتخزّن بعد أول نطق فتتشغّل فوراً بعدها بدل ما نولّدها كل مرة
CACHE_DIR = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"), "sound_os", "tts")
CACHE_MAX_CHARS = 70
CACHE_MAX_FILES = 150


def _cache_path(text, engine, model=""):
    if len(text) > CACHE_MAX_CHARS:
        return None
    key = hashlib.sha1(f"{engine}|{os.path.basename(model)}|{ESPEAK_VOICE}|{text}".encode("utf-8")).hexdigest()[:20]
    return os.path.join(CACHE_DIR, key + ".wav")


def _cache_store(wav, path):
    """wav جاهز (فيه الصمت المضاف) ← نحفظ نسخة منه ونحذف الأقدم لو زادت الملفات."""
    if not path:
        return
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        shutil.copyfile(wav, path)
        files = sorted((os.path.join(CACHE_DIR, f) for f in os.listdir(CACHE_DIR) if f.endswith(".wav")), key=os.path.getmtime)
        for old in files[:-CACHE_MAX_FILES]:
            os.remove(old)
    except OSError:
        pass


def _play(wav: str, pad: bool = True) -> bool:
    player = _player()
    if not player:
        return False
    if pad:
        _pad_wav(wav)
    try:
        return subprocess.run(player + [wav], capture_output=True, timeout=120).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _piper(text: str) -> bool:
    model = next((m for m in PIPER_MODELS if os.path.exists(m) and os.path.exists(m + ".json")), None)
    if not model:
        return False
    fd, wav = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        attempts = [[sys.executable, "-m", "piper", "-m", model, "-f", wav]]
        if shutil.which("piper"):
            attempts.append(["piper", "--model", model, "--output_file", wav])
        for command in attempts:
            for extra in (PIPER_EXTRA_ARGS, []):  # أولاً بإعدادات الأنعم، ولو الإصدار ما يعرفها نجرّب بدونها
                try:
                    done = subprocess.run(command + extra, input=text.encode("utf-8"), capture_output=True, timeout=90)
                except (OSError, subprocess.TimeoutExpired):
                    break
                if done.returncode == 0 and os.path.exists(wav) and os.path.getsize(wav) > 1000:
                    _pad_wav(wav)
                    _cache_store(wav, _cache_path(text, "piper", model))
                    return _play(wav, pad=False)
        return False
    finally:
        try:
            os.remove(wav)
        except OSError:
            pass


def _espeak(text: str) -> bool:
    exe = shutil.which("espeak-ng") or shutil.which("espeak")
    if not exe:
        return False
    base = [exe, "-v", ESPEAK_VOICE, "-s", str(ESPEAK_SPEED), "-g", str(ESPEAK_GAP)]
    fd, wav = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        # نولّد الصوت في ملف لنضيف له الصمت قبل تشغيله (بدل ما يتقص أوله)، وإلا ننطق مباشرة
        try:
            done = subprocess.run(base + ["-w", wav, "--", text], capture_output=True, timeout=120)
            if done.returncode == 0 and os.path.getsize(wav) > 1000:
                _pad_wav(wav)
                _cache_store(wav, _cache_path(text, "espeak-ng"))
                if _play(wav, pad=False):
                    return True
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            return subprocess.run(base + ["--", text], capture_output=True, timeout=120).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
    finally:
        try:
            os.remove(wav)
        except OSError:
            pass


def _spd(text: str) -> bool:
    exe = shutil.which("spd-say")
    if not exe:
        return False
    try:
        return subprocess.run([exe, "-w", "-l", "ar", "--", text], capture_output=True, timeout=120).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def available_engine():
    """اسم أول محرك صوت متوفر (للتشخيص)، أو None."""
    if any(os.path.exists(m) and os.path.exists(m + ".json") for m in PIPER_MODELS):
        return "piper"
    if shutil.which("espeak-ng") or shutil.which("espeak"):
        return "espeak-ng"
    if shutil.which("spd-say"):
        return "spd-say"
    return None


def say(text: str) -> bool:
    """ينطق النص ويرجع بعد انتهاء الكلام (حتى لا يلتقط المايك صوتنا). False إن لم يتوفر أي محرك صوت."""
    try:
        return _say(text)
    finally:
        sound_clock.mark(0.0)  # المستمع يتجاهل صدى كلامنا (مثلاً اسم وضع المايك اللي ديف نطقه)


def _say(text: str) -> bool:
    text = (text or "").strip()
    if not text:
        return False
    engine_name = available_engine()
    model = next((m for m in PIPER_MODELS if os.path.exists(m) and os.path.exists(m + ".json")), "")
    cached = _cache_path(text, engine_name, model) if engine_name in ("piper", "espeak-ng") else None
    if cached and os.path.exists(cached) and _play(cached, pad=False):  # نطقناها قبل كده: تشغيل فوري
        return True
    for engine in (_piper, _espeak, _spd):
        try:
            if engine(text):
                return True
        except Exception:
            continue
    return False
