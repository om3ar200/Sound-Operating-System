#!/usr/bin/env python3
"""gui.py: واجهة رسومية لمشروع Sound OS (تفتح في نافذة متصفح على 127.0.0.1 فقط، بدون أي مكتبة إضافية).

    python gui.py              # يفتح الواجهة
    python gui.py --no-browser # يطبع الرابط فقط

الأزرار بتشغّل نفس أوامر المشروع بالظبط وتعرض مخرجاتها لحظياً:
    اختبار المايك     ←  python final_code.py --level   (وبعده: wpctl set-volume @DEFAULT_AUDIO_SOURCE@ 40%)
    تسجيل البصمة      ←  python main.py --enroll
    تشغيل المشروع     ←  python main.py   (الوضع الكامل: بيستنى «ساوند»)
    أدوات المطور      ←  تشغيل main بطريقة مخصّصة (--enter / --text / --dry)، اختبار الموديل (python final_code.py)،
                         فحص Ollama وتسخينه،
                         نص ← Bash، فاحص الـvalidator، مستوى المايك (wpctl)

الواجهة لا تعدّل أي ملف في المشروع: هي بس بتشغّل أوامره وتقرأ طباعتها.
"""
import argparse
import codecs
import json
import os
import queue
import re
import secrets
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = HERE
TOKEN = secrets.token_urlsafe(16)
MIC = "@DEFAULT_AUDIO_SOURCE@"


# ───────────────────────── محلّلات المخرجات (كل مهمة تفهم طباعة أمرها) ─────────────────────────
METER_RE = re.compile(r"^\s*(\d+\.\d+)\s+(█*)\s*\|\s*3s max\s+(\d+\.\d+)\s*(.*?)\s*$")


class Task:
    """مهمة = أمر من أوامر المشروع. vm هو اللي بتعرضه الصفحة."""
    name = ""

    def __init__(self, opts):
        self.opts = opts or {}
        self.vm = {"running": True, "exit": None}

    def feed(self, text, live=False):
        """سطر كامل (أو جزء بعد \\r). يرجع True لو تغيّر العرض."""
        return False

    def feed_prompt(self, text):
        """نص بدون نهاية سطر (سؤال منتظر إدخال). يرجع True لو تغيّر العرض."""
        return False

    def on_input(self, text):
        pass

    def finish(self, code):
        self.vm["running"] = False
        self.vm["exit"] = code

    def show_in_log(self, text, live):
        return not live


class LevelTask(Task):
    """final_code.py --level"""
    name = "level"

    def __init__(self, opts):
        super().__init__(opts)
        self.noise, self.seen_clip = [], False
        self.vm.update(phase="loading", n=0, seconds=12, peak=0.0, held=0.0, status="", history=[],
                       mic="", report=None, verdict=None, wpctl=None)

    def show_in_log(self, text, live):
        return not METER_RE.match(text)

    def feed(self, text, live=False):
        vm = self.vm
        m = METER_RE.match(text)
        if m:
            vm["peak"], vm["held"] = float(m.group(1)), float(m.group(3))
            s = m.group(4)
            vm["status"] = ("CLIPPING" if "CLIPPING" in s else "HIGH" if "HIGH" in s
                            else "LOW" if "LOW" in s else "OK")
            self.seen_clip = self.seen_clip or vm["status"] == "CLIPPING"
            vm["n"] += 1
            vm["history"] = (vm["history"] + [vm["peak"]])[-60:]
            if vm["phase"] == "loading":
                vm["phase"] = "silent"
            return True
        if "المايك المستخدم" in text:
            vm["mic"] = text.split(":", 1)[-1].strip()
        elif text.lstrip().startswith("🔧"):  # الفحص ضبط المايك تلقائياً: نعرض النتيجة
            vm["wpctl"] = {"ok": True, "msg": "✅ " + text.strip().lstrip("🔧").strip()}
        elif "مدة الفحص" in text:
            m = re.search(r"مدة الفحص:\s*([\d.]+)", text)
            if m:
                vm["seconds"] = float(m.group(1))
        elif "اصمت" in text:
            vm["phase"] = "silent"
        elif "تكلم الآن" in text:
            vm["phase"] = "speak"
        elif text.strip().startswith(tuple(p for p, _ in VERDICT_LINES)):
            # الحكم يطبعه البرنامج نفسه (final_code.level_report): نعرضه كما هو بدل إعادة حسابه بعتبات قد تختلف
            kind = next(k for p, k in VERDICT_LINES if text.strip().startswith(p))
            vm["verdict"] = {"kind": kind, "text": text.strip()}
            if kind == "muted" and vm["report"]:
                vm["report"]["muted"] = True
        elif "ضوضاء الغرفة" in text:
            r = {"floor": None, "top": None, "vol": None, "muted": False}
            m1 = re.search(r"ضوضاء الغرفة:\s*([\d.]+)", text)
            m2 = re.search(r"أعلى قمة للكلام:\s*([\d.]+)", text)
            m3 = re.search(r"مستوى الإدخال الحالي:\s*(\d+)%", text)
            r["floor"] = float(m1.group(1)) if m1 else None
            r["top"] = float(m2.group(1)) if m2 else None
            r["vol"] = int(m3.group(1)) if m3 else None
            vm["report"] = r
        elif "المايك مكتوم" in text and vm["report"]:
            vm["report"]["muted"] = True
        else:
            return True  # سطر عادي: يظهر في السجل فقط
        return True

    def finish(self, code):
        super().finish(code)
        vm = self.vm
        vm["phase"] = "done"
        r = vm["report"]
        if vm["verdict"] is None and r and r["top"] is not None:
            floor, top = r["floor"] or 0.0, r["top"]
            # نفس منطق level_report في final_code.py، مع إظهار الحكم للحالات اللي الدالة بتسكت فيها
            if r["muted"]:
                vm["verdict"] = {"kind": "muted", "text": "🔇 المايك مكتوم: ألغِ الكتم من إعدادات الصوت."}
            elif floor >= 0.9:
                vm["verdict"] = {"kind": "noisy", "text": "🔴 الضوضاء المحيطة نفسها مقصوصة: المكان صاخب جداً أو الحساسية عالية."}
            elif top < max(0.03, 2 * floor):
                vm["verdict"] = {"kind": "nosignal", "text": "⚠️ لم يتم رصد صوت كافٍ أعلى من الضوضاء."}
            elif self.seen_clip or top > 0.95:
                vm["verdict"] = {"kind": "clipped", "text": "🔴 الصوت عالٍ جداً ومقصوص: ابعد عن المايك."}
            elif top < 0.2:
                vm["verdict"] = {"kind": "low", "text": "⚠️ الصوت منخفض: قرّب من المايك وتكلم بصوت أوضح."}
            else:
                vm["verdict"] = {"kind": "good", "text": "✅ المستوى مناسب وممتاز للتشغيل!"}


VERDICT_LINES = (("🔴 الضوضاء المحيطة نفسها", "noisy"), ("🔴 الصوت عالٍ", "clipped"), ("⚠️ الصوت منخفض", "low"), ("✅ المستوى", "good"),
                 ("⚠️ لم يتم رصد", "nosignal"), ("🔇 المايك مكتوم", "muted"))


class ModelTask(Task):
    """final_code.py (تسجيل مرة واحدة وتفريغ)"""
    name = "model"

    def __init__(self, opts):
        super().__init__(opts)
        self.vm.update(phase="loading", model="", mic="", rec_seconds=8, rec_started=None, text=None,
                       peak=None, clipped=None, duration=None, ratio=None, msgs=[])

    def feed(self, text, live=False):
        vm = self.vm
        if "جاري تحميل نموذج Whisper" in text:
            m = re.search(r"\((.+?)\)", text)
            vm["model"] = m.group(1) if m else ""
            vm["phase"] = "loading"
        elif "تم تحميل النموذج" in text:
            vm["phase"] = "loaded"
        elif "المايك المستخدم" in text:
            vm["mic"] = text.split(":", 1)[-1].strip()
        elif "تكلم الآن" in text:
            m = re.search(r"\((\d+)\s*ثوان", text)
            vm["rec_seconds"] = int(m.group(1)) if m else 8
            vm["rec_started"] = time.time() * 1000
            vm["phase"] = "recording"
        elif "تم التسجيل" in text:
            vm["phase"] = "processing"
        elif "أعلى مستوى للصوت" in text:
            m1 = re.search(r"أعلى مستوى للصوت:\s*([\d.]+)", text)
            m2 = re.search(r"العينات المقصوصة:\s*([\d.]+)%", text)
            vm["peak"] = float(m1.group(1)) if m1 else None
            vm["clipped"] = float(m2.group(1)) if m2 else None
        elif "مدة الصوت" in text:
            m1 = re.search(r"مدة الصوت:\s*([\d.]+)", text)
            m2 = re.search(r"نسبة الكلام:\s*([\d.]+)", text)
            vm["duration"] = float(m1.group(1)) if m1 else None
            vm["ratio"] = float(m2.group(1)) if m2 else None
        elif "جاري تحويل الكلام" in text:
            vm["phase"] = "transcribing"
        elif "النص المفرغ من الصوت" in text:
            m = re.search(r"النص المفرغ من الصوت:\s*'(.*)'\s*$", text)
            vm["text"] = m.group(1) if m else ""
            vm["phase"] = "done"
        elif text.lstrip().startswith("⚠️"):
            vm["msgs"] = (vm["msgs"] + [text.strip()])[-5:]
        else:
            return True
        return True

    def finish(self, code):
        super().finish(code)
        if self.vm["phase"] != "done":
            self.vm["phase"] = "error" if code not in (0, None) else "done"


class EnrollTask(Task):
    """main.py --enroll"""
    name = "enroll"

    def __init__(self, opts):
        super().__init__(opts)
        self.modes_only = bool((opts or {}).get("modes_only"))  # main.py --enroll-modes: أسماء أوضاع المايك فقط
        self.n_pos = self.n_cancel = self.n_cmd = 0
        self.cmd_seen = 0
        self.n_other = 6
        self.group = "wake"
        self.vm.update(group="wake", prompt="", k=0, count=0, done=0, total=18, wake_word="", cancel_word="",
                       warnings=[], saved=None, started=False)

    def _recompute(self):
        if self.modes_only:
            self.vm["total"] = self.n_cmd or 8
            return
        self.vm["total"] = (self.n_pos or 6) + self.n_cancel + self.n_cmd + self.n_other

    def feed(self, text, live=False):
        vm = self.vm
        m = re.search(r"سنسجّل «(.+?)»\s*(\d+)\s*مرات(?:،\s*ثم «(.+?)»\s*(\d+)\s*مرات)?", text)
        if m:
            vm["wake_word"], self.n_pos = m.group(1), int(m.group(2))
            if m.group(3):
                vm["cancel_word"], self.n_cancel = m.group(3), int(m.group(4))
            self._recompute()
            return True
        if "الآن كلمة الإلغاء" in text:
            self.group = vm["group"] = "cancel"
            return True
        if "الآن كلمات الأوامر" in text and text.strip().startswith("—"):
            m = re.search(r"\((\d+)\s*مرات لكل كلمة\)", text)
            self.n_cmd = text.count("«") * (int(m.group(1)) if m else 4)  # عدد الكلمات (كل كلمة بين « ») × مرات التسجيل
            self.cmd_seen = 0
            self.group = vm["group"] = "cmd"
            self._recompute()
            return True
        if "كلمات أخرى للمقارنة" in text and text.strip().startswith("—"):
            self.group = vm["group"] = "other"
            return True
        m = re.search(r"\((\d+)/(\d+)\)\s*(.*)$", text)
        if m and "🎙️" in text:
            k, count = int(m.group(1)), int(m.group(2))
            if self.group == "other":
                self.n_other = count
            if self.group == "cmd" and k == 1:
                self.cmd_seen += 1  # بداية كلمة أمر جديدة (كل كلمة لها عدّاد k/count خاص بها)
            base = {"wake": 0, "cancel": self.n_pos or count, "cmd": (self.n_pos or 0) + self.n_cancel,
                    "other": (self.n_pos or 0) + self.n_cancel + self.n_cmd}[self.group]
            if self.group == "cmd":
                base += max(self.cmd_seen - 1, 0) * count
            vm.update(k=k, count=count, prompt=m.group(3).strip(), done=base + k - 1, started=True)
            self._recompute()
            return True
        if "لم أسمع كلاماً" in text:
            vm["warnings"] = (vm["warnings"] + ["لم أسمع كلاماً واضحاً: أعد المحاولة بصوت أعلى وأقرب"])[-4:]
            return True
        m = re.search(r"تم حفظ البصمة في\s*(.+)$", text)
        if m:
            vm["saved"] = m.group(1).strip()
            vm["done"] = vm["total"]
            return True
        return True

    def finish(self, code):
        super().finish(code)


class MainTask(Task):
    """main.py [--enter | --text] [--dry]"""
    name = "main"

    def __init__(self, opts):
        super().__init__(opts)
        self.collecting = None
        self.confirm_lines = None
        self.vm.update(mode=self.opts.get("mode", "wake"), dry=bool(self.opts.get("dry")), status="starting",
                       status_text="⏳ جاري التشغيل وتحميل النماذج...", ready=False, awaiting="", confirm=None,
                       info=[], current=self._blank(), history=[])

    @staticmethod
    def _blank():
        return {"heard": "", "bash": [], "validation": None, "reason": "", "exec": []}

    def _archive(self):
        cur = self.vm["current"]
        if cur["heard"] or cur["bash"] or cur["exec"]:
            self.vm["history"] = ([cur] + self.vm["history"])[:30]
            self.vm["current"] = self._blank()
        self.collecting = None

    def _status(self, status, text):
        self.vm["status"], self.vm["status_text"] = status, text

    def feed(self, text, live=False):
        vm, cur, s = self.vm, self.vm["current"], text.strip()
        if self.confirm_lines is not None and not s.startswith("متأكد"):
            if s:
                self.confirm_lines.append(text.rstrip())
            return True
        if s.startswith("⚠️ الأمر ده هيحذف"):
            self.confirm_lines = []
            return True
        if "بانتظار كلمة التنبيه" in s:
            self._archive()
            self._status("listening", s.replace("(Ctrl+C للخروج)", "").strip())
            vm["awaiting"] = ""
        elif "سمعتك!" in s:
            self._status("woke", s)
        elif "أنتظر بدء كلامك" in s:
            self._status("recording", s)
        elif s.startswith("🗣️ سمعتُ:"):
            self._archive()
            vm["current"]["heard"] = s.split(":", 1)[1].strip()
            self._status("processing", "🧠 جاري تحويل الكلام إلى أمر Bash...")
        elif s == "Generated Bash:":
            if cur["validation"] is not None:  # أمر مكتوب جديد (من غير "سمعتُ") بعد طلب سابق خلص
                self._archive()
                cur = vm["current"]
            self.collecting = "bash"
            self._status("processing", "🧠 جاري التحقق من الأمر وتنفيذه...")
        elif s.startswith("Validation:"):
            self.collecting = "exec"
            cur["validation"] = "APPROVED" if "APPROVED" in s else "REJECTED"
        elif self.collecting == "bash":
            if s:
                cur["bash"].append(text.rstrip())
        elif self.collecting == "exec":
            if s.startswith("(") and cur["validation"] == "REJECTED" and not cur["reason"]:
                cur["reason"] = s.strip("()")
            elif s:
                cur["exec"].append(s)
        elif "النماذج جاهزة" in s:
            vm["ready"] = True
            if vm["status"] == "starting":
                self._status("ready", "✅ النماذج جاهزة")
        elif s.startswith(("🚫", "لم أسمع", "لم أفهم", "تم إلغاء")):
            self._status("idle", s)
        elif "Exiting Sound OS" in s:
            self._status("stopped", "⏹ تم الإيقاف")
        elif s.startswith(("📂", "🆕", "♻️", "ℹ️", "⚠️", "❌", "   إن", "Error", "Dry run")) or s.startswith("Sound Operating"):
            vm["info"] = (vm["info"] + [s])[-8:]
        return True

    def feed_prompt(self, text):
        vm, s = self.vm, text.strip()
        if "(y/n)" in s and self.confirm_lines is not None:
            cwd = ""
            lines = []
            for ln in self.confirm_lines:
                m = re.search(r"\(في المجلد:\s*(.+)\)", ln)
                if m:
                    cwd = m.group(1)
                else:
                    lines.append(ln.strip())
            vm["confirm"] = {"lines": lines, "cwd": cwd}
            return True
        if s.startswith("Enter command"):
            vm["awaiting"] = "اكتب أمرك هنا (exit للخروج)"
            self._status("waiting", "⌨️ اكتب الأمر")
            return True
        if "اضغط Enter" in s:
            vm["awaiting"] = "اضغط «تكلم» أو اكتب أمراً (exit للخروج)"
            self._status("waiting", "🎙️ اضغط «تكلم» أو اكتب الأمر")
            return True
        return False

    def on_input(self, text):
        self.vm["confirm"] = None
        self.confirm_lines = None
        self.vm["awaiting"] = ""

    def finish(self, code):
        super().finish(code)
        self.vm.update(awaiting="", confirm=None)
        if self.vm["status"] not in ("stopped",):
            self._status("stopped", "⏹ توقف البرنامج" + ("" if code in (0, None) else f" (كود {code})"))


TASKS = {"level": LevelTask, "model": ModelTask, "enroll": EnrollTask, "main": MainTask}


# ───────────────────────── wpctl ─────────────────────────
def wpctl(*args):
    try:
        r = subprocess.run(["wpctl", *args], capture_output=True, text=True, timeout=5)
        return r.returncode, (r.stdout + r.stderr).strip()
    except FileNotFoundError:
        return 127, "wpctl مش موجود (محتاج PipeWire/WirePlumber)"
    except subprocess.TimeoutExpired:
        return 124, "wpctl اتأخر في الرد"


def mic_volume():
    volume, muted, detail = project_import("mic_control").get_volume()  # wpctl وإلا pactl
    if volume is None:
        return {"ok": False, "msg": detail or "تعذّر قراءة مستوى المايك"}
    return {"ok": True, "percent": round(volume * 100), "muted": muted}


def set_mic_volume(percent):
    """wpctl set-volume @DEFAULT_AUDIO_SOURCE@ 40%  ثم قراءة النتيجة للتأكيد."""
    try:
        percent = max(0, min(100, int(percent)))
    except (TypeError, ValueError):
        percent = 40
    ok, detail = project_import("mic_control").set_volume(percent / 100)
    if not ok:
        return {"ok": False, "msg": f"❌ تعذّر ضبط المايك: {detail}"}
    now = mic_volume()
    shown = now.get("percent", percent)
    return {"ok": True, "percent": shown, "msg": f"✅ تم ضبط مستوى المايك على {shown}% (بـ{detail})"}


# ───────────────────────── الأدوات (دوال المشروع الخفيفة) ─────────────────────────
def project_import(name):
    if PROJECT not in sys.path:
        sys.path.insert(0, PROJECT)
    return __import__(name)


def reject_reason(bash):
    """نفس رسائل main.process عند رفض الـvalidator."""
    validator = project_import("validator")
    names = [(c.split() or [""])[0] for c in validator.split_commands(bash)]
    limit = getattr(validator, "MAX_COMMANDS", 3)
    if bash.strip() == "UNSUPPORTED":
        return "الطلب ليس أمر نظام مدعوماً"
    if any(n in ("rm", "rmdir") for n in names):
        return "الحذف مسموح لملف أو فولدر فاضي واحد فقط في الطلب، بدون -r/-f ولا * ولا مسار خارج المجلد الحالي"
    if len(names) > limit:
        return f"أقصى عدد أوامر في الطلب الواحد {limit}"
    return "الأمر خارج الأوامر المسموحة في validator.py"


# ───────────────────────── عدد مرات نطق كل كلمة عند تسجيل البصمة ─────────────────────────
ENROLL_SETTINGS_FILE = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config"),
                                    "sound_os", "enroll_settings.json")  # نفس مكان wake_word.ENROLL_SETTINGS_FILE
ENROLL_DEFAULTS = {"wake": 6, "commands": 4}
ENROLL_MIN, ENROLL_MAX = 3, 20


def enroll_settings(body=None):
    """get/set: عدد مرات نطق كلمة التنبيه والإلغاء (wake) وكل كلمة أمر (commands). تسري من أول تسجيل جديد."""
    values = dict(ENROLL_DEFAULTS)
    try:
        with open(ENROLL_SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        for key in values:
            if isinstance(saved.get(key), int) and not isinstance(saved.get(key), bool):
                values[key] = min(max(saved[key], ENROLL_MIN), ENROLL_MAX)
    except (OSError, ValueError, AttributeError):
        pass
    if (body or {}).get("action") == "set":
        for key in values:
            try:
                values[key] = min(max(int(body.get(key)), ENROLL_MIN), ENROLL_MAX)
            except (TypeError, ValueError):
                pass
        try:
            os.makedirs(os.path.dirname(ENROLL_SETTINGS_FILE), exist_ok=True)
            with open(ENROLL_SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(values, f)
        except OSError as error:
            return {"ok": False, "msg": f"تعذّر حفظ الإعداد: {error}", **values, "min": ENROLL_MIN, "max": ENROLL_MAX}
    return {"ok": True, "msg": "", **values, "min": ENROLL_MIN, "max": ENROLL_MAX}


# ───────────────────────── توقيت إنهاء الكلام ومهلة الإلغاء ─────────────────────────
TIMING_SETTINGS_FILE = os.path.join(os.path.dirname(ENROLL_SETTINGS_FILE), "command_timing.json")  # نفس مكان wake_word.TIMING_SETTINGS_FILE
TIMING_DEFAULTS = {"pause": 1.5, "grace": 2.0}  # نفس wake_word.COMMAND_PAUSE و CANCEL_GRACE_SECONDS
TIMING_RANGES = {"pause": (0.5, 3.0), "grace": (0.0, 6.0)}


def timing_settings(body=None):
    """get/set: pause = صمت بالثواني ينهي جملتك، grace = مهلة الإلغاء/التكملة بعدها. يسري على الأمر الجاي مباشرة."""
    values = dict(TIMING_DEFAULTS)

    def clamp(key, value):
        low, high = TIMING_RANGES[key]
        return round(min(max(float(value), low), high), 2)

    try:
        with open(TIMING_SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        for key in values:
            if isinstance(saved.get(key), (int, float)) and not isinstance(saved.get(key), bool):
                values[key] = clamp(key, saved[key])
    except (OSError, ValueError, AttributeError):
        pass
    if (body or {}).get("action") == "reset":  # نمسح الملف المحفوظ فترجع القيم الافتراضية
        values = dict(TIMING_DEFAULTS)
        try:
            os.remove(TIMING_SETTINGS_FILE)
        except FileNotFoundError:
            pass
        except OSError as error:
            return {"ok": False, "msg": f"تعذّر مسح الإعداد المحفوظ: {error}", **values}
    if (body or {}).get("action") == "set":
        for key in values:
            try:
                values[key] = clamp(key, body.get(key))
            except (TypeError, ValueError):
                pass
        try:
            os.makedirs(os.path.dirname(TIMING_SETTINGS_FILE), exist_ok=True)
            with open(TIMING_SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(values, f)
        except OSError as error:
            return {"ok": False, "msg": f"تعذّر حفظ الإعداد: {error}", **values}
    return {"ok": True, "msg": "", **values}


# ───────────────────────── حساسية التقاط الكلمات (ساوند/الإلغاء مقابل كلمات الأوامر والأوضاع) ─────────────────────────
DETECT_SETTINGS_FILE = os.path.join(os.path.dirname(ENROLL_SETTINGS_FILE), "detect_settings.json")  # نفس مكان wake_word.DETECT_SETTINGS_FILE
DETECT_DEFAULTS = {"wake": 0.6, "command": 0.4, "wake_retry": 1.35, "command_retry": 1.25}
DETECT_RANGES = {"wake": (0.0, 1.0), "command": (0.0, 1.0), "wake_retry": (1.0, 2.0), "command_retry": (1.0, 2.0)}


def detect_settings(body=None):
    """get/set/reset: wake = تساهل «ساوند» والإلغاء، command = تساهل كلمات الأوامر وأسماء الأوضاع (0 صارم ... 1 متساهل).
    wake_retry / command_retry = نطاق «المحاولة التانية» (1.0 مقفولة ... 2.0 واسعة): عبارة قريبة من الكلمة ولسه ما عدّتش
    بتتحسب محاولة أولى، والتانية القريبة في أقل من 8 ثواني بتتقبل. بتسري على الاستماع الجاي (من غير إعادة تشغيل ولا تسجيل)."""
    values = dict(DETECT_DEFAULTS)

    def clamp(key, value):
        low, high = DETECT_RANGES[key]
        return round(min(max(float(value), low), high), 2)

    try:
        with open(DETECT_SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        for key in values:
            if isinstance(saved.get(key), (int, float)) and not isinstance(saved.get(key), bool):
                values[key] = clamp(key, saved[key])
    except (OSError, ValueError, AttributeError):
        pass
    action = (body or {}).get("action")
    if action == "reset":
        values = dict(DETECT_DEFAULTS)
        try:
            os.remove(DETECT_SETTINGS_FILE)
        except FileNotFoundError:
            pass
        except OSError as error:
            return {"ok": False, "msg": f"تعذّر مسح الإعداد المحفوظ: {error}", **values}
    if action == "set":
        for key in values:
            try:
                values[key] = clamp(key, body.get(key))
            except (TypeError, ValueError):
                pass
        try:
            os.makedirs(os.path.dirname(DETECT_SETTINGS_FILE), exist_ok=True)
            with open(DETECT_SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(values, f)
        except OSError as error:
            return {"ok": False, "msg": f"تعذّر حفظ الإعداد: {error}", **values}
    return {"ok": True, "msg": "", **values}


# ───────────────────────── شرح الأمر بصوت رجل (speak.py) ─────────────────────────
def speech_settings(action):
    """get: الحالة الحالية | toggle: تشغيل/إيقاف شرح الأمر بالصوت بعد التنفيذ (يقرؤه main.py قبل كل أمر فيسري فوراً)."""
    try:
        sp = project_import("speak")
    except Exception as error:
        return {"ok": False, "msg": f"تعذّر تحميل speak.py من {PROJECT}: {error}"}
    if action == "toggle":
        sp.set_enabled(not sp.is_enabled())
    enabled, engine = sp.is_enabled(), sp.available_engine()
    reply = {"ok": True, "enabled": enabled, "engine": engine, "msg": ""}
    if action == "toggle":
        if not enabled:
            reply["msg"] = "🔇 صوت ديف اتوقف: الصفارات والكلام المكتوب فاضلين زي ما هم"
        elif engine is None:
            reply.update(ok=False, msg="⚠️ اتشغّل، لكن مفيش محرك صوت: شغّل ./setup_voice.sh أو ثبّت espeak-ng")
        else:
            reply["msg"] = f"🔊 صوت ديف اتشغّل: هيتكلم بعد كل صفارة (المحرك: {engine})"
            threading.Thread(target=lambda: sp.say("أنا ديف، هتسمعني من دلوقتي"), daemon=True).start()
    return reply


# ───────────────────────── أوضاع حساسية المايك (mic_modes.py) ─────────────────────────
def mic_modes_api(body):
    """list | add (name, volume) | delete (name) | apply (name): أوضاع مثل «المترو» و«الجامعة» تُفعَّل بالنطق (تسجيل نطقها من تبويب البصمة)."""
    try:
        mm = project_import("mic_modes")
    except Exception as error:
        return {"ok": False, "msg": f"تعذّر تحميل mic_modes.py من {PROJECT}: {error}", "modes": []}
    action, name = body.get("action", "list"), body.get("name", "")
    reply = {"ok": True, "msg": ""}
    if action == "add":
        reply.update({k: v for k, v in mm.add_mode(name, body.get("volume")).items() if k in ("ok", "msg")})
    elif action == "delete":
        reply.update({k: v for k, v in mm.delete_mode(name).items() if k in ("ok", "msg")})
    elif action == "apply":
        ok, msg, _ = mm.apply_mode(name)
        reply.update(ok=ok, msg=msg)
    reply["modes"] = mm.status()
    return reply


# ───────────────────────── اختصارات الكيبورد (shortcuts.py) ─────────────────────────
def shortcuts_api(body):
    """list | set (kind, accel) | trigger (kind) | register: اختصار كيبورد لكل أمر صوتي. التنفيذ في main.py (السوكت)."""
    try:
        sc = project_import("shortcuts")
    except Exception as error:
        return {"ok": False, "msg": f"تعذّر تحميل shortcuts.py من {PROJECT}: {error}"}
    action, kind = body.get("action", "list"), str(body.get("kind", ""))
    reply = {"ok": True, "msg": ""}
    if action == "set":
        reply["ok"], reply["msg"] = sc.set_accel(kind, str(body.get("accel", "")))
    elif action == "trigger":
        if not sc.known_kind(kind):
            return {"ok": False, "msg": "أمر غير معروف"}
        reply["ok"], reply["msg"] = sc.send_trigger(kind)
    elif action == "register":
        reply["ok"], reply["msg"] = sc.register_gnome()
    mapping = sc.load()
    reply["commands"] = [{**c, "accel": mapping.get(c["kind"], ""), "cmd": sc.trigger_command(c["kind"])} for c in sc.commands()]
    info = sc.ping(0.5) if hasattr(sc, "ping") else None
    reply["listening"] = info is not None
    reply["keys"] = (info or {}).get("keys")  # حالة مستمع الكيبورد العام في main.py: on / no-permission / no-device
    reply["gnome"] = sc.gnome_available()
    reply["prefix"] = getattr(sc, "PREFIX", "Enter")  # الزر الثابت مع كل الاختصارات
    reply["global_prefix"] = getattr(sc, "GLOBAL_PREFIX", "Ctrl+Alt")  # بدل Enter في اختصار النظام العام (GNOME)
    return reply


# ───────────────────────── المساعد التلقائي (systemd) ─────────────────────────
SERVICE = "sound-os"
RESUME_SERVICE_AFTER_TASK = True  # لو الواجهة وقّفت المساعد التلقائي عشان مهمة، ترجّعه لما المهمة تخلص أو الواجهة تتقفل
SERVICE_STATES = {  # ActiveState ← (لون الشارة، النص)
    "active": ("ok", "شغّال"), "activating": ("info", "بيشتغل..."), "deactivating": ("info", "بيقف..."),
    "inactive": ("warn", "واقف"), "failed": ("bad", "وقف بخطأ (journalctl --user -u sound-os)"),
}


def service_state():
    """حالة خدمة sound-os (التشغيل التلقائي لـ main.py) من systemd."""
    try:
        out = subprocess.run(["systemctl", "--user", "show", SERVICE, "-p", "ActiveState", "-p", "LoadState"],
                             capture_output=True, text=True, timeout=5).stdout
    except FileNotFoundError:
        return {"ok": False, "cls": "bad", "label": "systemctl مش موجود", "msg": "systemctl مش موجود على الجهاز"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "cls": "bad", "label": "systemctl اتأخر", "msg": "systemctl اتأخر في الرد"}
    info = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    if info.get("LoadState", "not-found") == "not-found":
        return {"ok": True, "installed": False, "cls": "", "label": "غير مثبّت", "state": "not-installed",
                "msg": "المساعد التلقائي مش متثبّت: شغّل ./install_autostart.sh من التيرمنال"}
    state = info.get("ActiveState", "unknown")
    cls, label = SERVICE_STATES.get(state, ("", state))
    return {"ok": True, "installed": True, "state": state, "cls": cls, "label": label, "msg": ""}


def assistant_service(action):
    """systemctl --user stop|start sound-os (أو status): يوقف/يرجّع المساعد التلقائي ليتحرر المايك للواجهة.
    الإيقاف مؤقت: لا يلغي التشغيل التلقائي في المرة الجاية (لإلغائه: ./uninstall_autostart.sh)."""
    if action == "status":
        return service_state()
    if action not in ("stop", "start"):
        return {"ok": False, "msg": "أمر غير معروف"}
    current = service_state()
    if not current.get("installed"):
        return current
    if action == "start" and RUNNER.running():
        return {**current, "ok": False,
                "msg": f"في مهمة شغّالة من الواجهة ({RUNNER.task.name}) وماسكة المايك: وقّفها الأول وبعدها شغّل المساعد التلقائي"}
    if action == "stop":
        RUNNER.resume_service = False  # إنت اللي وقّفته بإيديك: ما نرجّعوش لوحدنا
    try:
        r = subprocess.run(["systemctl", "--user", action, SERVICE], capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return {**service_state(), "ok": False, "msg": f"systemctl {action} اتأخر في الرد"}
    after = service_state()
    if r.returncode != 0:
        return {**after, "ok": False, "msg": (r.stderr or r.stdout).strip() or f"systemctl {action} فشل"}
    after["msg"] = ("⏹️ تم إيقاف المساعد: المايك بقى متاح للواجهة" if action == "stop"
                    else "▶️ تم تشغيل المساعد (هتسمع ثلاث نغمات صاعدة لما يجهز (بعد تحميل النماذج))")
    return after


def run_tool(name, text):
    try:
        ai = project_import("ai_command")
        validator = project_import("validator")
    except Exception as error:  # ملف ناقص أو مكتبة غير موجودة
        return {"ok": False, "msg": f"تعذّر تحميل ملفات المشروع من {PROJECT}: {error}"}
    try:
        if name == "check":
            model = ai.check_llm()
            return {"ok": True, "msg": f"✅ Ollama شغّال والموديل جاهز{': ' + str(model) if model else ''}"}
        if name == "warm":
            started = time.time()
            ai.warm_up()
            return {"ok": True, "msg": f"🔥 تم تسخين الموديل في {time.time() - started:.1f} ثانية"}
        if name == "generate":
            text = (text or "").strip()
            if not text:
                return {"ok": False, "msg": "اكتب طلباً أولاً"}
            started = time.time()
            bash = ai.generate_bash(text, use_context=False)  # اختبار الموديل لوحده: من غير سياق أوامر سابقة
            ok = validator.validate_bash(bash)
            return {"ok": True, "bash": bash, "valid": ok, "reason": "" if ok else reject_reason(bash),
                    "commands": validator.split_commands(bash) if ok else [], "secs": round(time.time() - started, 1)}
        if name == "validate":
            text = (text or "").strip()
            if not text:
                return {"ok": False, "msg": "اكتب أمر Bash أولاً"}
            ok = validator.validate_bash(text)
            return {"ok": True, "bash": text, "valid": ok, "reason": "" if ok else reject_reason(text),
                    "commands": validator.split_commands(text) if ok else []}
    except Exception as error:  # LLMError وغيره: رسالته مكتوبة للمستخدم أصلاً
        return {"ok": False, "msg": f"❌ {error}"}
    return {"ok": False, "msg": "أداة غير معروفة"}


# ───────────────────────── البث للصفحة ─────────────────────────
BOT_MOODS = {"sleep", "loading", "waiting", "wake", "listening", "grace", "thinking", "working", "ask",
             "happy", "sad", "oops", "confused", "cancel"}  # نفس حالات robot_signal.py


class Hub:
    def __init__(self):
        self.lock = threading.Lock()
        self.clients = []
        self.vms = {}
        self.log = deque(maxlen=600)
        self.bot = None  # آخر حالة للروبوت «ديف» (تتبعت للصفحة اللي تتفتح بعد ما المشروع بدأ)

    def _send(self, obj):
        data = json.dumps(obj, ensure_ascii=False)
        with self.lock:
            for q in list(self.clients):
                try:
                    q.put_nowait(data)
                except queue.Full:
                    pass

    def vm(self, name, vm):
        self.vms[name] = json.loads(json.dumps(vm))
        self._send({"t": "vm", "task": name, "vm": self.vms[name]})

    def line(self, text, kind=""):
        self.log.append({"s": text, "k": kind})
        self._send({"t": "log", "s": text, "k": kind})

    def event(self, obj):
        self._send(obj)

    def subscribe(self):
        q = queue.Queue(maxsize=2000)
        with self.lock:
            self.clients.append(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)

    def robot(self, mood, text="", sub="", keep=True):
        msg = {"t": "robot", "m": mood, "text": text, "sub": sub}
        if keep:  # keep=False: كلمة عابرة من فحص المايك («ابدأ كلام») ما تتخزّنش كآخر حالة للصفحات اللي تتفتح بعدين
            self.bot = msg
        self._send(msg)

    def hello(self):
        return {"t": "hello", "vms": self.vms, "log": list(self.log), "project": PROJECT, "py": sys.executable, "robot": self.bot}


class Runner:
    """يشغّل مهمة واحدة في الوقت (كلها بتستخدم المايك) ويقرأ مخرجاتها."""

    def __init__(self, hub):
        self.hub = hub
        self.lock = threading.Lock()
        self.proc = None
        self.task = None
        self.resume_service = False  # الواجهة هي اللي وقّفت المساعد التلقائي (يرجع بعد المهمة)
        self.sub = None  # شغلة صوتية جوّا main.py (حساسية ← level، تسجيل/جديد ← enroll): شاشتها الحيّة تظهر في تبويبها
        self.holding = False  # أثناء «إعادة من الأول»: لا نرجّع المساعد التلقائي بين المهمتين

    def _free_mic_from_service(self):
        """المساعد التلقائي (systemd) لو شغّال بيكون ماسك المايك وبيسمع «ساوند» معاك: نوقفه قبل أي مهمة من الواجهة."""
        if service_state().get("state") not in ("active", "activating", "reloading"):
            return
        self.hub.line("⏹ المساعد التلقائي كان شغّال وماسك المايك: وقّفته مؤقتاً لحد ما المهمة دي تخلص", "wpctl")
        try:
            r = subprocess.run(["systemctl", "--user", "stop", SERVICE], capture_output=True, text=True, timeout=30)
        except subprocess.TimeoutExpired:
            self.hub.line("⚠️ systemctl stop اتأخر: ممكن المايك يكون لسه مشغول", "wpctl")
            return
        if r.returncode == 0:
            self.resume_service = RESUME_SERVICE_AFTER_TASK
        else:
            self.hub.line("⚠️ ما قدرتش أوقّف المساعد التلقائي: " + ((r.stderr or r.stdout).strip() or "systemctl stop فشل"), "wpctl")

    def resume_service_if_needed(self):
        with self.lock:
            if not self.resume_service or self.running() or self.holding:
                return
            self.resume_service = False
        try:
            r = subprocess.run(["systemctl", "--user", "start", SERVICE], capture_output=True, text=True, timeout=30)
        except subprocess.TimeoutExpired:
            return
        self.hub.line("▶️ رجّعت المساعد التلقائي (هتسمع ثلاث نغمات صاعدة لما يجهز)" if r.returncode == 0
                      else "⚠️ ما قدرتش أرجّع المساعد التلقائي: " + (r.stderr or r.stdout).strip(), "wpctl")

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, name, opts):
        with self.lock:
            if name not in TASKS:
                return {"ok": False, "error": "مهمة غير معروفة"}
            if self.running():
                return {"ok": False, "error": f"في مهمة شغّالة دلوقتي ({self.task.name}): وقّفها الأول"}
            script, args = {
                "level": ("final_code.py", ["--level"]),
                "model": ("final_code.py", []),
                "enroll": ("main.py", ["--enroll-modes"] if (opts or {}).get("modes_only") else ["--enroll"]),
                "main": ("main.py", {"wake": [], "enter": ["--enter"], "text": ["--text"]}.get((opts or {}).get("mode", "wake"), [])
                         + (["--dry"] if (opts or {}).get("dry") else [])),
            }[name]
            path = os.path.join(PROJECT, script)
            if not os.path.isfile(path):
                return {"ok": False, "error": f"الملف {script} مش موجود في {PROJECT}"}
            cwd = ((opts or {}).get("cwd") or "").strip() or PROJECT
            cwd = os.path.expanduser(cwd)
            if not os.path.isdir(cwd):
                return {"ok": False, "error": f"مجلد التنفيذ مش موجود: {cwd}"}
            self._free_mic_from_service()
            env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1", SOUND_OS_FROM_GUI="1")
            if name == "level":
                # «ابدأ كل فحص من N%» اختياري ومنفصل عن الضبط التلقائي: لو شغّالين معاً يرجع كل فحص لنفس الرقم فلا يتراكم الرفع
                start_pct = (opts or {}).get("start_pct")
                if start_pct is not None:
                    start_vol = set_mic_volume(start_pct)
                    self.hub.line(start_vol["msg"], "wpctl")
                    time.sleep(1.0)  # نسيب مسار الصوت يستقر قبل ما الفحص يفتح المايك (تغيير المستوى يعمل نقرة/قفزة لحظية)
                if not (opts or {}).get("auto_vol"):
                    args = args + ["--no-adjust"]
            cmd = [sys.executable, "-u", path, *args]
            try:
                self.proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.STDOUT, bufsize=0, start_new_session=True)
            except OSError as error:
                return {"ok": False, "error": f"تعذّر التشغيل: {error}"}
            self.task = TASKS[name](opts)
            shown = "python " + " ".join([script, *args])
            self.hub.event({"t": "active", "task": name})
            self.hub.line(f"$ {shown}", "cmd")
            self.hub.vm(name, self.task.vm)
            threading.Thread(target=self._reader, args=(self.proc, self.task), daemon=True).start()
            return {"ok": True, "cmd": shown}

    def _emit(self, task, text, live):
        bot = re.fullmatch(r"\s*🤖 (\{.*\})\s*", text)
        if bot:  # إشارات الروبوت «ديف» (robot_signal.py): ولا تظهر في السجل
            try:
                data = json.loads(bot.group(1))
                kind = str(data.get("b", ""))
                if re.fullmatch(r"[a-z]{1,12}", kind):  # صفارة من أي مهمة (فحص المايك، التسجيل، المشروع): ديف يصفّرها
                    self.hub.event({"t": "beep", "kind": kind})
                elif task.name in ("main", "level"):  # اختبار المايك كمان: ديف يكتب «ابدأ كلام» بعد صفارة البدء
                    mood = str(data.get("m", ""))
                    if mood in BOT_MOODS:
                        self.hub.robot(mood, str(data.get("t", ""))[:200], str(data.get("s", ""))[:160], keep=task.name == "main")
            except ValueError:
                pass
            return
        mic = re.fullmatch(r"\s*🧭 GUI:mic=(\d{1,3})(:muted)?\s*", text)
        if mic and task.name == "main":  # كلمة up/down: الرقم الجديد لمستوى المايك يوصل للخانة فوراً (ولا يظهر في السجل)
            self.hub.event({"t": "mic", "percent": int(mic.group(1)), "muted": bool(mic.group(2))})
            return
        lv = re.fullmatch(r"\s*🧭 GUI:(level|enroll)-(start|end)(?::(\w+))?\s*", text)
        if lv and task.name == "main":  # «حساسية» / «تسجيل» / «جديد»: main.py شغّال الشغلة بنفسه، فنغذّي تبويبها من مخرجاته
            kind, state, extra = lv.groups()
            if state == "start":
                if self.sub:
                    self._finish_sub()
                self.sub = LevelTask({}) if kind == "level" else EnrollTask({"modes_only": extra == "modes"})
                self.sub.vm["embedded"] = True  # الصفحة ما تعتبرهوش مهمة شغّالة (المهمة الشغّالة هي main)
                self.hub.vm(self.sub.name, self.sub.vm)
            elif self.sub and self.sub.name == kind:
                self._finish_sub()
            return
        if self.sub and task.name == "main":
            sub = self.sub
            changed = sub.feed(text, live)
            if sub.show_in_log(text, live) and text.strip():
                self.hub.line(text.rstrip())
            if changed:
                self.hub.vm(sub.name, sub.vm)
            return
        goto = re.fullmatch(r"\s*🧭 GUI:(main|level|enroll)\s*", text)
        if goto and task.name == "main":  # من main.py الشغّال من الواجهة: افتح التبويب المطلوب (ولا يظهر في السجل)
            self.hub.event({"t": "goto", "tab": goto.group(1)})
            return
        changed = task.feed(text, live)
        if task.show_in_log(text, live) and text.strip():
            self.hub.line(text.rstrip())
        if changed:
            self.hub.vm(task.name, task.vm)

    def _finish_sub(self, code=0):
        sub, self.sub = self.sub, None
        if sub:
            sub.finish(code)
            self.hub.vm(sub.name, sub.vm)

    def _drain(self, buf, task):
        start = i = 0
        while i < len(buf):
            c = buf[i]
            if c == "\n":
                self._emit(task, buf[start:i], False)
                start = i + 1
            elif c == "\r":
                if i + 1 < len(buf) and buf[i + 1] == "\n":
                    self._emit(task, buf[start:i], False)
                    i += 1
                    start = i + 1
                else:
                    if buf[start:i].strip():
                        self._emit(task, buf[start:i], True)
                    start = i + 1
            i += 1
        return buf[start:]

    def _reader(self, proc, task):
        fd = proc.stdout.fileno()
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        buf, prompted = "", False
        while True:
            ready, _, _ = select.select([fd], [], [], 0.15)
            if ready:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                buf = self._drain(buf + decoder.decode(chunk), task)
                prompted = False
            elif buf.strip() and not prompted:
                prompted = True  # سكوت بعد نص بدون سطر جديد = سؤال منتظر إدخالك
                if task.feed_prompt(buf):
                    self.hub.vm(task.name, task.vm)
                self.hub.line(buf.rstrip(), "prompt")
        if buf.strip():
            self._emit(task, buf, False)
        code = proc.wait()
        if task.name == "main" and self.sub:  # main اتوقف في نص الشغلة الصوتية
            self._finish_sub(None)
        task.finish(code)
        if self.task is task:  # (لو بدأت مهمة جديدة بدلها بعد «إعادة من الأول» ما نكتبش فوق عرضها)
            self.hub.vm(task.name, task.vm)
        self.hub.line(f"■ انتهى الأمر (كود الخروج {code})", "end")
        if task.name == "level" and task.vm.get("wpctl"):
            self.hub.line(task.vm["wpctl"]["msg"], "wpctl")
        with self.lock:
            if self.proc is proc:
                self.proc = None
            idle = self.proc is None
        if idle:
            self.hub.event({"t": "active", "task": None})
        if task.name == "main" and self.task is task:
            self.hub.bot = None
        self.resume_service_if_needed()

    def restart(self, name, opts):
        """يوقف المهمة الشغّالة ويبدأ `name` من أولها. (لا نرجّع المساعد التلقائي بينهم: هنبدأ مهمة جديدة على طول.)"""
        if name not in TASKS:
            return {"ok": False, "error": "مهمة غير معروفة"}
        self.holding = True
        try:
            if self.running():
                self.stop(wait=True)
                end = time.time() + 5
                while self.running() and time.time() < end:
                    time.sleep(0.1)
            return self.start(name, opts)
        finally:
            self.holding = False

    def send(self, text):
        with self.lock:
            if not self.running():
                return {"ok": False, "error": "مفيش مهمة شغّالة"}
            try:
                self.proc.stdin.write((text + "\n").encode("utf-8"))
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError):
                return {"ok": False, "error": "المهمة قفلت المدخل"}
            task = self.task
        task.on_input(text)
        self.hub.vm(task.name, task.vm)
        if text.strip():
            self.hub.line(f"» {text}", "input")
        return {"ok": True}

    def stop(self, wait=False):
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return {"ok": False, "error": "مفيش مهمة شغّالة"}

        def escalate():
            for sig, delay in ((signal.SIGINT, 6), (signal.SIGTERM, 3), (signal.SIGKILL, 2)):
                try:
                    os.killpg(proc.pid, sig)
                except (ProcessLookupError, PermissionError):
                    return
                end = time.time() + delay
                while time.time() < end:
                    if proc.poll() is not None:
                        return
                    time.sleep(0.1)

        t = threading.Thread(target=escalate, daemon=True)
        t.start()
        if wait:
            t.join(12)
        return {"ok": True}


HUB = Hub()
RUNNER = Runner(HUB)
SERVER = None


# ───────────────────────── خادم HTTP (محلي فقط + توكن) ─────────────────────────
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args):
        pass

    def _ok_host(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        origin = self.headers.get("Origin")
        if host not in ("127.0.0.1", "localhost"):
            return False
        if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
            return False
        return True

    def _token(self):
        query = parse_qs(urlparse(self.path).query)
        return self.headers.get("X-Token") or (query.get("t") or [""])[0]

    def _auth(self):
        return self._ok_host() and secrets.compare_digest(self._token(), TOKEN)

    def _json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        if not self._auth():
            return self._json({"ok": False, "error": "forbidden"}, 403)
        if path == "/":
            try:
                with open(os.path.join(HERE, "gui_page.html"), "rb") as f:
                    data = f.read()
            except OSError:
                return self._json({"ok": False, "error": "gui_page.html مش موجود جنب gui.py"}, 500)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        elif path == "/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            q = HUB.subscribe()
            try:
                self.wfile.write(f"data: {json.dumps(HUB.hello(), ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.flush()
                while True:
                    try:
                        self.wfile.write(f"data: {q.get(timeout=10)}\n\n".encode("utf-8"))
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                HUB.unsubscribe(q)
        else:
            self._json({"ok": False, "error": "not found"}, 404)

    def do_POST(self):
        if not self._auth():
            return self._json({"ok": False, "error": "forbidden"}, 403)
        try:
            size = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(size) or b"{}") if size <= 1_000_000 else {}
        except (ValueError, json.JSONDecodeError):
            return self._json({"ok": False, "error": "bad request"}, 400)
        path = urlparse(self.path).path
        if path == "/api/start":
            return self._json(RUNNER.start(body.get("task"), body.get("opts") or {}))
        if path == "/api/stop":
            return self._json(RUNNER.stop())
        if path == "/api/restart":  # «إعادة من الأول»: يوقف المهمة الشغّالة (من غير ما يمس البصمة المحفوظة) ويبدأها تاني
            return self._json(RUNNER.restart(body.get("task"), body.get("opts") or {}))
        if path == "/api/enroll_settings":
            return self._json(enroll_settings(body))
        if path == "/api/timing":
            return self._json(timing_settings(body))
        if path == "/api/detect":
            return self._json(detect_settings(body))
        if path == "/api/stdin":
            return self._json(RUNNER.send(str(body.get("text", ""))[:2000]))
        if path == "/api/wpctl":
            action = body.get("action")
            if action == "set":
                return self._json(set_mic_volume(body.get("percent", 40)))
            if action == "unmute":
                ok, detail = project_import("mic_control").unmute()
                return self._json({"ok": ok, "msg": "🔊 تم إلغاء كتم المايك" if ok else detail})
            return self._json(mic_volume())
        if path == "/api/modes":
            return self._json(mic_modes_api(body))
        if path == "/api/shortcuts":
            return self._json(shortcuts_api(body))
        if path == "/api/speech":
            return self._json(speech_settings(body.get("action", "get")))
        if path == "/api/service":
            return self._json(assistant_service(body.get("action", "status")))
        if path == "/api/tool":
            return self._json(run_tool(body.get("name"), body.get("text")))
        if path == "/api/shutdown":
            self._json({"ok": True})
            threading.Thread(target=shutdown, daemon=True).start()
            return
        self._json({"ok": False, "error": "not found"}, 404)


def shutdown():
    RUNNER.stop(wait=True)
    RUNNER.resume_service_if_needed()
    if SERVER:
        SERVER.shutdown()


def _state_path():
    base = os.environ.get("XDG_RUNTIME_DIR") or os.path.join(os.path.expanduser("~"), ".cache")
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, "sound-os-gui.json")


def running_gui_url():
    """لو في واجهة شغّالة بالفعل (مثلاً فتحتها بكلمة «واجهة» وهي مفتوحة) يرجع رابطها، وإلا None."""
    try:
        with open(_state_path(), encoding="utf-8") as f:
            state = json.load(f)
        os.kill(int(state["pid"]), 0)
        socket.create_connection(("127.0.0.1", int(state["port"])), timeout=1).close()
        return state["url"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_gui_state(port, url):
    try:
        fd = os.open(_state_path(), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # فيه التوكن: لك وحدك
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "port": port, "url": url}, f)
    except OSError:
        pass


def clear_gui_state():
    try:
        with open(_state_path(), encoding="utf-8") as f:
            if json.load(f).get("pid") == os.getpid():
                os.remove(_state_path())
    except (OSError, ValueError):
        pass


def open_window(url):
    """نافذة تطبيق لو كروم/كروميوم موجود، وإلا المتصفح الافتراضي."""
    for browser in ("google-chrome", "chromium", "chromium-browser"):
        try:
            subprocess.Popen([browser, f"--app={url}", "--window-size=1180,820"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return
        except OSError:
            continue
    webbrowser.open(url)


def main(argv=None):
    global PROJECT, SERVER
    parser = argparse.ArgumentParser(description="واجهة رسومية لمشروع Sound OS")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--project", default=HERE, help="مجلد المشروع (الافتراضي: مكان gui.py)")
    args = parser.parse_args(argv)
    PROJECT = os.path.abspath(args.project)

    existing = running_gui_url()
    if existing:  # واجهة شغّالة بالفعل: نفتح نافذتها بدل ما نشغّل نسخة تانية
        print("الواجهة شغّالة بالفعل: بفتح نافذتها.")
        if not args.no_browser:
            open_window(existing)
        return 0

    for port in range(args.port, args.port + 20):
        try:
            SERVER = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    else:
        print("❌ مفيش بورت فاضي (8765-8784).")
        return 1
    SERVER.daemon_threads = True
    url = f"http://127.0.0.1:{port}/?t={TOKEN}"
    print("=" * 50)
    print("Sound OS GUI")
    print(f"المشروع: {PROJECT}")
    print(f"الرابط : {url}")
    print("Ctrl+C للإغلاق")
    print("=" * 50)
    save_gui_state(port, url)
    if not args.no_browser:
        open_window(url)
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=shutdown, daemon=True).start())
    try:
        SERVER.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        RUNNER.stop(wait=True)
        RUNNER.resume_service_if_needed()
        clear_gui_state()
        SERVER.server_close()
    print("\nتم إغلاق الواجهة.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
