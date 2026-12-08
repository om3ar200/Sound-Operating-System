"""shortcuts.py: اختصارات الكيبورد للأوامر الصوتية (ساوند، up، down، حساسية، ...). كل اختصار = قول الكلمة بصوتك.

  الاختصار = Enter (ثابت مع كل الأوامر، بيتحط تلقائي) + مفتاح واحد بتختاره لكل أمر، والاتنين مع بعض. الاختصارات القديمة (زي Ctrl+Alt+U) بتتحوّل لـ Enter + آخر مفتاح فيها.
  الاختصارات بتتحفظ في ~/.config/sound_os/shortcuts.json ({"up": "Enter+U", ...}) وبتتظبط من تبويب «اختصارات الكيبورد» في الواجهة.

  إزاي بتوصل الضغطة لـ main.py:
    الواجهة (لو هي المفتوحة) أو  trigger.py KIND  ← سوكت يونكس (start_server) جوّا main.py ← طابور ← wake_word.WakeListener.wait()
    الاختصار العام (والواجهة مش في المقدّمة): الواجهة بتسجّله في GNOME (register_gnome) ليشغّل  trigger.py KIND؛ غير GNOME اربطه بنفسك.
    (GNOME ما بيربطش مفتاحين عاديين مع بعض، فالعام بيتسجّل بـ Ctrl+Alt + نفس المفتاح: Enter+U في الواجهة = Ctrl+Alt+U في النظام.)
  Enter + المفتاح بيشتغل كمان في أي برنامج، والواجهة مقفولة: main.py بيسمع الكيبورد (start_key_listener، قراءة /dev/input) ومحتاج صلاحية group «input» مرة واحدة.
  الملف ده خفيف (مفيهوش Whisper) عشان trigger.py والواجهة يستوردوه بسرعة.
"""
import ast
import collections
import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FRESH_SECONDS = 3.0     # ضغطة اتأخّرت أكتر من كده (المساعد كان مشغول) بتتنسي، فما تنفّذش فجأة بعد وقت
DEDUPE_SECONDS = 0.4    # نفس الأمر مرتين في أقل من كده (اختصار الواجهة + اختصار النظام) = ضغطة واحدة

# الأوامر: kind ← (الكلمة الافتراضية، شرح قصير). الكلمة الحقيقية بتتقرا من wake_word.py (لو غيّرتها).
BASE = {
    "wake": ("ساوند", "بداية أمر جديد (زي قول «ساوند»)"),
    "up": ("up", "رفع مستوى المايك خطوة"),
    "down": ("down", "خفض مستوى المايك خطوة"),
    "level": ("حساسية", "فحص حساسية المايك"),
    "enroll": ("تسجيل", "إعادة تسجيل البصمة (اضغطه مرتين للتأكيد)"),
    "enroll_new": ("جديد", "تسجيل الكلمات الناقصة بس"),
    "gui": ("واجهة", "فتح الواجهة"),
    "speech": ("الراوي", "تشغيل/إيقاف صوت ديف"),
    "cancel": ("إلغاء", "إلغاء الأمر وقت تسجيله (قبل ما يتنفّذ)"),
}
MODE_PREFIX = "mode:"

# الاختصار = Enter (ثابت مع كل الأوامر، بيتحط تلقائي) + مفتاح واحد بيختاره المستخدم لكل أمر
PREFIX = "Enter"
# المفتاح التاني: حرف إنجليزي أو رقم أو F1-F12 أو واحد من دول (Space وTab مستبعدين لأنهم بيضغطوا الأزرار وينقلوا التركيز، وDelete بيمسح الاختصار وقت التسجيل)
NAMED_KEYS = {"Up", "Down", "Left", "Right", "Home", "End", "PageUp", "PageDown", "Insert"}
FKEYS = {f"F{i}" for i in range(1, 13)}
# GNOME ما بيربطش مفتاحين عاديين مع بعض (Enter + حرف)، فالاختصار العام في النظام = Ctrl+Alt + نفس المفتاح
GLOBAL_MODS = ("Ctrl", "Alt")
GLOBAL_PREFIX = "+".join(GLOBAL_MODS)


# ───────────────────────── الإعدادات ─────────────────────────
def config_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "sound_os", "shortcuts.json")


def _read_const(name, default):
    """يقرا ثابت (مثل VOICE_COMMANDS) من wake_word.py بدون استيراده (استيراده بيحمّل Whisper)."""
    try:
        with open(os.path.join(HERE, "wake_word.py"), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
                return ast.literal_eval(node.value)
    except (OSError, SyntaxError, ValueError):
        pass
    return default


def commands() -> list:
    """كل الأوامر القابلة للاختصار: [{kind, word, desc}] (الأوامر الأساسية ثم أوضاع المايك زي «المترو»)."""
    words = _read_const("VOICE_COMMANDS", {})
    wake = _read_const("WAKE_WORDS", [BASE["wake"][0]])
    out = []
    for kind, (word, desc) in BASE.items():
        if kind == "wake":
            word = (wake or [word])[0]
        elif kind == "cancel":
            word = _read_const("CANCEL_WORD", word)
        else:
            word = words.get(kind, word)
        out.append({"kind": kind, "word": word, "desc": desc})
    try:
        sys.path.insert(0, HERE)
        import mic_modes
        for mode in mic_modes.list_modes():
            out.append({"kind": MODE_PREFIX + mode["name"], "word": mode["name"], "desc": f"وضع المايك «{mode['name']}»"})
    except Exception:
        pass
    return out


def known_kind(kind: str) -> bool:
    return kind in BASE or (kind.startswith(MODE_PREFIX) and 0 < len(kind) <= 80 and kind.isprintable())


def normalize(accel: str, lenient: bool = False):
    """يرجع («Enter+U»، None) أو (None، سبب الرفض). بيقبل «U» أو «Enter+U».
    lenient=True (لقراءة اختصارات قديمة زي «Ctrl+Alt+U») بياخد آخر مفتاح بس."""
    parts = [p.strip() for p in str(accel or "").split("+") if p.strip()]
    if not parts:
        return None, "اختصار فاضي"
    key, before = parts[-1], parts[:-1]
    if not lenient and any(p.lower() != PREFIX.lower() for p in before):
        return None, f"الاختصار = {PREFIX} (ثابت) + مفتاح واحد بس: اختار المفتاح التاني"
    if key.lower() == PREFIX.lower():
        return None, f"{PREFIX} ثابت مع كل الأوامر: اختار مفتاح تاني معاه"
    key = key.upper() if len(key) == 1 else next((n for n in NAMED_KEYS | FKEYS if n.lower() == key.lower()), key)
    if not (re.fullmatch(r"[A-Z0-9]", key) or key in NAMED_KEYS or key in FKEYS):
        return None, f"المفتاح «{key}» غير مدعوم (حروف إنجليزي وأرقام وF1-F12 والأسهم وHome/End/PageUp/PageDown/Insert)"
    return f"{PREFIX}+{key}", None


def load() -> dict:
    """{kind: اختصار}، والفاسد يتشال."""
    try:
        with open(config_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out, seen = {}, set()
    for kind, accel in data.items():
        canon, _ = normalize(accel, lenient=True) if isinstance(accel, str) else (None, None)  # القديم (Ctrl+Alt+U) ← Enter+U
        if canon and known_kind(kind) and canon not in seen:
            out[kind] = canon
            seen.add(canon)
    return out


def _save(mapping: dict) -> None:
    path = config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(mapping, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def accel_of(kind: str) -> str:
    return load().get(kind, "")


def set_accel(kind: str, accel: str):
    """يحفظ (أو يمسح لو accel فاضي) اختصار أمر. يرجع (نجح؟، رسالة). نفس الاختصار لأمرين = مرفوض."""
    if not known_kind(kind):
        return False, "أمر غير معروف"
    mapping = load()
    if not str(accel or "").strip():
        mapping.pop(kind, None)
        _save(mapping)
        return True, "اتمسح الاختصار"
    canon, reason = normalize(accel)
    if not canon:
        return False, reason
    for other, existing in mapping.items():
        if existing == canon and other != kind:
            return False, f"{canon} مستخدم بالفعل لأمر تاني"
    mapping[kind] = canon
    _save(mapping)
    return True, f"اتحفظ: {canon}"


# ───────────────────────── الطابور والمقاطعة (جوّا main.py) ─────────────────────────
class KeyTrigger(Exception):
    """بيتفعّل جوّا الاستماع لما تيجي ضغطة اختصار، عشان الاستماع يقف ويشوف الأمر."""


_pending = collections.deque()  # (kind, time.monotonic())
_lock = threading.Lock()
_armed = False
_main_ident = None
_last_push = {}


def _on_signal(signum, frame):
    global _armed
    if _armed:
        _armed = False  # مرة واحدة: بعدها ما يترفعش استثناء تاني إلا لو الاستماع اتفعّل من جديد
        raise KeyTrigger()


def install() -> None:
    """يُنادى مرة من الخيط الرئيسي في main.py قبل الاستماع."""
    global _main_ident
    _main_ident = threading.get_ident()
    if hasattr(signal, "SIGUSR1"):
        signal.signal(signal.SIGUSR1, _on_signal)


@contextlib.contextmanager
def interruptible():
    """جوّا الـ with، أي ضغطة اختصار بتقطع الاستماع بـ KeyTrigger (استمع جوّا try/except KeyTrigger)."""
    global _armed
    _armed = True
    try:
        yield
    finally:
        _armed = False


def push(kind: str) -> bool:
    """يضيف ضغطة للطابور ويصحّي الاستماع. False لو تكرار سريع لنفس الأمر."""
    now = time.monotonic()
    with _lock:
        if now - _last_push.get(kind, -1e9) < DEDUPE_SECONDS:
            return False
        _last_push[kind] = now
        _pending.append((kind, now))
    if _main_ident is not None and hasattr(signal, "pthread_kill"):
        try:
            signal.pthread_kill(_main_ident, signal.SIGUSR1)
        except (OSError, ValueError):
            pass
    return True


def pop_fresh(kinds=None, exclude=()):
    """أقدم ضغطة لسه جديدة (وتطابق kinds لو اتحددت ومش في exclude)، ويشيلها. القديمة بتتنسي."""
    now = time.monotonic()
    with _lock:
        while _pending and now - _pending[0][1] > FRESH_SECONDS:
            _pending.popleft()
        for item in list(_pending):
            if (kinds is None or item[0] in kinds) and item[0] not in exclude:
                _pending.remove(item)
                return item[0]
    return None


def clear(kind=None) -> None:
    with _lock:
        for item in list(_pending):
            if kind is None or item[0] == kind:
                _pending.remove(item)


def wait_for(kind: str, seconds: float) -> bool:
    """ينتظر ضغطة نفس الأمر تاني خلال seconds (تأكيد لأمر خطير زي «تسجيل»)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if pop_fresh({kind}):
            return True
        time.sleep(0.05)
    return False


# ───────────────────────── السوكت (main.py بيسمع، trigger.py والواجهة بيبعتوا) ─────────────────────────
def socket_path() -> str:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and os.path.isdir(runtime):
        return os.path.join(runtime, "sound_os.sock")
    return f"/tmp/sound_os-{os.getuid()}.sock"


def send_trigger(kind: str, timeout: float = 1.5):
    """(نجح؟، رسالة). kind = «ping» لمجرد معرفة إن المساعد شغّال."""
    path = socket_path()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(path)
            s.sendall((kind + "\n").encode("utf-8"))
            reply = s.recv(64).decode("utf-8", "replace").strip()
    except (FileNotFoundError, ConnectionRefusedError):
        return False, "المساعد (main.py) مش شغّال دلوقتي: شغّله الأول"
    except OSError as error:
        return False, f"تعذّر الوصول للمساعد: {error}"
    if reply == "ok" or reply.startswith("pong"):
        return True, "اتبعت للمساعد"
    return False, "المساعد رفض الأمر" if reply == "bad" else f"رد غير متوقع: {reply}"


def ping(timeout: float = 0.5):
    """None لو المساعد مش شغّال، وإلا {"keys": حالة مستمع الكيبورد: on / no-permission / no-device / off}."""
    path = socket_path()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(path)
            sock.sendall(b"ping\n")
            reply = sock.recv(64).decode("utf-8", "replace").strip()
    except OSError:
        return None
    if not reply.startswith("pong"):
        return None
    return {"keys": reply.partition("keys=")[2] or "off"}


def start_server() -> bool:
    """يفتح سوكت الاستقبال (من main.py). False لو في مساعد تاني شغّال على نفس السوكت."""
    path = socket_path()
    if os.path.exists(path):
        if send_trigger("ping", 0.5)[0]:
            return False
        try:
            os.remove(path)  # سوكت قديم من تشغيل سابق انتهى
        except OSError:
            pass
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(path)
        os.chmod(path, 0o600)  # لك وحدك
    except OSError:
        server.close()
        return False
    server.listen(4)

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                try:
                    conn.settimeout(1.0)
                    kind = conn.recv(256).decode("utf-8", "replace").strip()
                    if kind == "ping":
                        conn.sendall(f"pong keys={_key_state['state']}\n".encode())
                    elif known_kind(kind):
                        push(kind)
                        conn.sendall(b"ok\n")
                    else:
                        conn.sendall(b"bad\n")
                except OSError:
                    pass

    threading.Thread(target=serve, daemon=True).start()

    def cleanup():
        try:
            server.close()
            os.remove(path)
        except OSError:
            pass

    import atexit
    atexit.register(cleanup)
    return True


# ───────────────────── Enter + مفتاح في أي برنامج (من غير الواجهة) ─────────────────────
# main.py بيقرا أحداث الكيبورد من /dev/input (evdev) من غير أي مكتبة، وبيشغّل الأمر لما تضغط Enter ومفتاحه مع بعض.
# محتاج صلاحية قراءة الأجهزة: المستخدم يكون في group «input» (مرة واحدة). الضغطة بتوصل للبرنامج اللي قدامك كمان (مجرد مراقبة، مش حجب).
_key_state = {"state": "off"}  # off | on | no-permission | no-device
_EV_KEY, _KEY_ENTER, _KEY_KPENTER = 1, 28, 96
_EV = struct.Struct("llHHi")  # struct input_event: وقت (2 long) + type + code + value
_MOD_CODES = {29, 97, 56, 100, 125, 126}  # Ctrl وAlt وSuper (شمال/يمين): ضغطة بيهم مش اختصارنا
_CODE_NAMES = {**{c: n for c, n in zip(range(2, 12), "1234567890")},
               **dict(zip((16, 17, 18, 19, 20, 21, 22, 23, 24, 25), "QWERTYUIOP")),
               **dict(zip((30, 31, 32, 33, 34, 35, 36, 37, 38), "ASDFGHJKL")),
               **dict(zip((44, 45, 46, 47, 48, 49, 50), "ZXCVBNM")),
               **{c: f"F{i}" for i, c in enumerate(range(59, 69), 1)}, 87: "F11", 88: "F12",
               103: "Up", 108: "Down", 105: "Left", 106: "Right", 102: "Home", 107: "End", 104: "PageUp", 109: "PageDown", 110: "Insert"}


class _Chord:
    """بيتابع ضغطات الكيبورد (code, value: 1 ضغط / 0 إفلات / 2 تكرار) ويرجّع اسم المفتاح لما يتضغط وEnter ماسكه.
    الترتيب: Enter الأول وبعدين المفتاح (عكسه مش بنعتبره اختصار عشان الكتابة السريعة ما تفعّلش أوامر بالغلط)."""

    def __init__(self):
        self.enters, self.mods = set(), set()

    def reset(self):
        self.enters.clear(); self.mods.clear()

    def feed(self, code: int, value: int):
        if value == 2:
            return None
        down = value == 1
        if code in (_KEY_ENTER, _KEY_KPENTER):
            (self.enters.add if down else self.enters.discard)(code)
        elif code in _MOD_CODES:
            (self.mods.add if down else self.mods.discard)(code)
        elif down and self.enters and not self.mods:
            return _CODE_NAMES.get(code)
        return None


_lookup = {"mtime": object(), "map": {}}


def _kind_for_key(name: str):
    """الأمر المربوط بـ Enter+name (بيعيد قراءة shortcuts.json لو اتغيّر من الواجهة)."""
    try:
        mtime = os.path.getmtime(config_path())
    except OSError:
        mtime = None
    if mtime != _lookup["mtime"]:
        _lookup["map"] = {accel: kind for kind, accel in load().items()}
        _lookup["mtime"] = mtime
    return _lookup["map"].get(f"{PREFIX}+{name}")


def find_keyboards(dev_dir: str = "/dev/input", known=()):
    """يفتح أجهزة الكيبورد الجديدة. يرجع ({path: fd}، سبب لو مفيش حاجة اتفتحت: no-permission / no-device)."""
    import fcntl
    import glob
    found, denied = {}, False
    for path in sorted(glob.glob(os.path.join(dev_dir, "event*"))):
        if path in known:
            continue
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except PermissionError:
            denied = True
            continue
        except OSError:
            continue
        bits = bytearray(96)  # EVIOCGBIT(EV_KEY): أنهي مفاتيح الجهاز بيدعمها
        try:
            fcntl.ioctl(fd, (2 << 30) | (len(bits) << 16) | (ord("E") << 8) | (0x20 + _EV_KEY), bits)
        except OSError:
            os.close(fd)
            continue
        if all(bits[c // 8] >> (c % 8) & 1 for c in (_KEY_ENTER, 30, 22)):  # Enter وA وU: كيبورد حقيقي مش ماوس أو زرار طاقة
            found[path] = fd
        else:
            os.close(fd)
    return found, ("no-permission" if denied and not found and not known else "no-device" if not found and not known else "")


def key_listener_message() -> str:
    state = _key_state["state"]
    if state == "on":
        return "⌨️ Enter + المفتاح شغّال في أي برنامج (حتى والواجهة مقفولة)"
    if state == "no-permission":
        return ("⚠️ Enter + المفتاح هيشتغل في الواجهة بس: main.py مش قادر يقرا الكيبورد. نفّذ مرة واحدة:  sudo usermod -aG input $USER  "
                "وبعدها تسجيل خروج ودخول (أو restart) وشغّله تاني. (بديل: «سجّل الاختصارات في النظام» في الواجهة)")
    if state == "no-device":
        return "ℹ️ Enter + المفتاح خارج الواجهة: ملقيتش كيبورد في /dev/input"
    return ""


def start_key_listener(devices=None) -> str:
    """يبدأ يسمع الكيبورد في thread (من main.py). devices={path: fd} للاختبار. يرجع الحالة: on / no-permission / no-device."""
    import select
    fds, own = (dict(devices), False) if devices is not None else (None, True)
    if own:
        fds, reason = find_keyboards()
        _key_state["state"] = "on" if fds else reason
        if not fds:
            return _key_state["state"]
    else:
        _key_state["state"] = "on"

    def run():
        tracker, last_scan = _Chord(), time.monotonic()
        while True:
            if not fds:
                time.sleep(2.0)
            else:
                try:
                    ready = select.select(list(fds.values()), [], [], 2.0)[0]
                except (OSError, ValueError):
                    ready = []
                    for path, fd in list(fds.items()):  # جهاز اتفصل
                        try:
                            os.fstat(fd)
                        except OSError:
                            fds.pop(path, None)
                    tracker.reset()
                for fd in ready:
                    try:
                        data = os.read(fd, _EV.size * 32)
                    except BlockingIOError:
                        continue
                    except OSError:
                        for path, f in list(fds.items()):
                            if f == fd:
                                fds.pop(path, None)
                                with contextlib.suppress(OSError):
                                    os.close(fd)
                        tracker.reset()
                        continue
                    for offset in range(0, len(data) - _EV.size + 1, _EV.size):
                        _, _, etype, code, value = _EV.unpack_from(data, offset)
                        if etype != _EV_KEY:
                            continue
                        name = tracker.feed(code, value)
                        kind = _kind_for_key(name) if name else None
                        if kind:
                            push(kind)
            if own and time.monotonic() - last_scan > 15:  # كيبورد اتوصّل بعد التشغيل
                last_scan = time.monotonic()
                new, _ = find_keyboards(known=set(fds))
                fds.update(new)

    threading.Thread(target=run, daemon=True, name="sound-os-keys").start()
    return _key_state["state"]


# ───────────────────────── اختصار عام في GNOME ─────────────────────────
GNOME_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
GNOME_BASE = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/"
_GNOME_KEYS = {"Up": "Up", "Down": "Down", "Left": "Left", "Right": "Right", "Space": "space", "Enter": "Return", "Tab": "Tab",
               "Home": "Home", "End": "End", "PageUp": "Page_Up", "PageDown": "Page_Down", "Insert": "Insert", "Delete": "Delete"}


def global_accel(accel: str) -> str:
    """اختصار النظام لاختصار الواجهة: «Enter+U» ← «Ctrl+Alt+U» (GNOME ما بيقبلش مفتاحين عاديين مع بعض)."""
    return "+".join(GLOBAL_MODS + (accel.split("+")[-1],))


def to_gnome(accel: str) -> str:
    parts = global_accel(accel).split("+")
    mods = {"Ctrl": "<Control>", "Alt": "<Alt>", "Shift": "<Shift>", "Super": "<Super>"}
    key = parts[-1]
    key = _GNOME_KEYS.get(key, key.lower() if len(key) == 1 else key)
    return "".join(mods[m] for m in parts[:-1]) + key


def trigger_command(kind: str) -> str:
    return f"{shlex.quote(sys.executable)} {shlex.quote(os.path.join(HERE, 'trigger.py'))} {shlex.quote(kind)}"


def _gs(*args):
    return subprocess.run(["gsettings", *args], capture_output=True, text=True, timeout=5)


def gnome_available() -> bool:
    if not shutil.which("gsettings"):
        return False
    try:
        return _gs("get", GNOME_SCHEMA, "custom-keybindings").returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def register_gnome():
    """يسجّل كل الاختصارات الحالية كاختصارات عامة في GNOME (تشتغل والواجهة مش مفتوحة)، ويشيل اللي سجّلناه قبل كده.
    يرجع (نجح؟، رسالة). مفيش اختصارات ← يشيل اللي سجّلناه بس."""
    if not gnome_available():
        return False, "gsettings/GNOME مش متاح هنا: اربط الاختصار يدوياً في إعدادات النظام بالأمر اللي جنب كل أمر"
    try:
        current = re.findall(r"'([^']+)'", _gs("get", GNOME_SCHEMA, "custom-keybindings").stdout)
        others = [p for p in current if "/soundos-" not in p]
        ours = []
        for kind, accel in load().items():
            path = f"{GNOME_BASE}soundos-{hashlib.md5(kind.encode('utf-8')).hexdigest()[:10]}/"
            schema = f"{GNOME_SCHEMA}.custom-keybinding:{path}"
            word = next((c["word"] for c in commands() if c["kind"] == kind), kind)
            for key, value in (("name", f"Sound OS: {word}"), ("command", trigger_command(kind)), ("binding", to_gnome(accel))):
                result = _gs("set", schema, key, value)
                if result.returncode != 0:
                    return False, f"فشل التسجيل في GNOME: {result.stderr.strip() or 'سبب غير معروف'}"
            ours.append(path)
        merged = others + ours
        value = "[" + ", ".join(f"'{p}'" for p in merged) + "]" if merged else "@as []"
        result = _gs("set", GNOME_SCHEMA, "custom-keybindings", value)
        if result.returncode != 0:
            return False, f"فشل التسجيل في GNOME: {result.stderr.strip() or 'سبب غير معروف'}"
    except (OSError, subprocess.SubprocessError) as error:
        return False, f"فشل التسجيل في GNOME: {error}"
    return True, (f"اتسجّل {len(ours)} اختصار في GNOME بـ {GLOBAL_PREFIX} + المفتاح (بتشتغل في أي برنامج والواجهة مقفولة)" if ours
                  else "اتشالت اختصارات Sound OS من GNOME")
