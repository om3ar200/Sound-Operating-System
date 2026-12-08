"""كلمة التنبيه (Wake word) بدون أي مفتاح أو حساب أو مكتبة إضافية.

طريقتان (WAKE_METHOD):

  "template" (الافتراضية): بصمة صوتك للكلمة. تسجّلها مرة واحدة بالأمر  python main.py --enroll
      ثم نقارن كل عبارة يسمعها المايك ببصمتك (سمات MFCC + خوارزمية DTW). سريعة جداً ولا تعتمد على فهم نموذج
      لكلمة عربية قصيرة، فلا تتأثر بأخطاء التفريغ (سوان / سويد / سوند...). تعمل بصوتك أنت، وعلى المايك الذي سجّلت عليه.

  "asr": نفرّغ العبارة بنموذج Whisper صغير ونبحث عن الكلمة في النص (أقل دقة مع الكلمات القصيرة).
"""
import atexit
import audio_utils
import robot_signal
import shortcuts
import sound_clock
import mic_modes
import difflib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import wave

import numpy as np
import speech_recognition as sr
from faster_whisper import WhisperModel

# ───────────────────────── الإعدادات ─────────────────────────
WAKE_METHOD = "template"   # "template" (بصمة صوتك، الأدق) | "asr" (بحث عن الكلمة في تفريغ Whisper)

# اسم الكلمة. الأولى تظهر في الرسائل وتُطلب في التسجيل، وهي (مع الباقي) كلمات البحث في طريقة asr
WAKE_WORDS = ["ساوند", "sound"]

# ملف البصمة: في مجلد ثابت داخل حسابك (~/.config/sound_os) فلا يضيع عند إعادة فك مجلد المشروع أو نقله
_CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config"), "sound_os")
WAKE_TEMPLATE_FILE = os.path.join(_CONFIG_DIR, "wake_templates.json")
# عدد مرات نطق كل كلمة عند التسجيل: يتغيّر من خانات تبويب «تسجيل البصمة» في الواجهة (يُقرأ عند بداية كل تسجيل)
ENROLL_SETTINGS_FILE = os.path.join(_CONFIG_DIR, "enroll_settings.json")
# حساسية التقاط الكلمات (من تبويب «تشغيل المشروع» في الواجهة، وتُقرأ مع كل استماع فتسري فوراً):
# 0 = صارم جداً ... 1 = متساهل جداً. «ساوند» والإلغاء متساهلين شوية (لو اتلقطت غلط بس بيبدأ تسجيل ويبطل لوحده)،
# وكلمات الأوامر والأوضاع أصرم (لأنها بتغيّر حاجة فعلاً: مستوى المايك، تسجيل البصمة...).
DETECT_SETTINGS_FILE = os.path.join(_CONFIG_DIR, "detect_settings.json")
DETECT_DEFAULTS = {"wake": 0.6, "command": 0.4}
DEAF_AFTER_SOUND = 0.6  # ثانية: عبارة بدأت قبل نهاية أي صوت صدر من البرنامج بالمدة دي تُتجاهل (صدى صفاراتنا وكلام ديف)
# ───── فلاتر ضد الالتقاط الغلط لكلمات الأوامر وأسماء الأوضاع (مش لكلمة «ساوند»: غلطتها بتكلّف صفارة بس) ─────
# الكلمة اللي بتغيّر حاجة فعلاً (وضع مايك، تسجيل بصمة...) لازم تكون: (1) فيها صوت بشري دوري (حروف علة) مش نقرة أو
# هسيس أو دوشة، و(2) معزولة: صمت حواليها من الناحيتين، مش جزء من كلام متواصل (فيديو، تلفزيون، ناس بتتكلم) اتقطّع.
# التفاصيل: speech_shape(). لو بتمنع كلمتك الحقيقية، قلّل MIN_VOICED_FRAMES أو VOICING_MIN أو ISOLATION_EDGE_FRAMES.
MIN_VOICED_FRAMES = 6      # أقل عدد إطارات (كل إطار 10 مللي) فيها نغمة صوت دورية داخل الكلمة
VOICING_MIN = 0.40         # قوة الدورية (0 = ضوضاء ... 1 = نغمة نقية) اللي تعدّ الإطار «صوت بشري»
ISOLATION_EDGE_FRAMES = 6  # لازم أول وآخر 60 مللي من العبارة يكونوا هادئين (الكلمة مش ماسكة في طرف العبارة)
# محاولة تانية لكلمة «ساوند»: لو عبارتين قريبتين جداً منها (لسه ما عدّتش العتبة) اتقالوا في أقل من WAKE_RETRY_SECONDS،
# التانية تتقبل (الناس بتكرر الكلمة لما ما تتلقطش). نفس الفكرة بتمنع «لازم أقولها تلات مرات».
# (v38+) المحاولة التانية بقت لكل الكلمات مش «ساوند» بس: كلمة الإلغاء وكلمات الأوامر وأسماء الأوضاع كمان. الفرق إن الأوامر والأوضاع
# نطاقها أضيق (COMMAND_NEAR_MISS_RATIO) ولسه لازم تعدّي فلاتر الصوت البشري والعزلة والصدى، لأنها بتغيّر حاجة فعلاً.
# النطاقين بيتغيّروا من كارت «التقاط الكلمات» في الواجهة (1.0 = المحاولة التانية مقفولة).
WAKE_NEAR_MISS_RATIO = 1.35     # «ساوند» والإلغاء
COMMAND_NEAR_MISS_RATIO = 1.25  # كلمات الأوامر وأسماء الأوضاع
WAKE_RETRY_SECONDS = 8.0
RETRY_RANGE = (1.0, 2.0)
# تفعيلات كلمات الأوامر والأوضاع: بنسجّل سطراً (يظهر في سجل الواجهة) ونحفظ آخر TRIGGER_KEEP عبارات صوتية في
# ~/.config/sound_os/triggers/ لو فيه تفعيل غلط تسمعه وتعرف إيه اللي اتلقط. لتعطيل الحفظ: TRIGGER_DUMP = False
TRIGGER_DUMP = True
TRIGGER_KEEP = 12
TRIGGER_DIR = os.path.join(_CONFIG_DIR, "triggers")
ENROLL_COUNT_MIN, ENROLL_COUNT_MAX = 3, 20  # أقل من 3 عينات ما تكفي لحساب البصمة، وأكتر من 20 يضيّع وقتك
# توقيت إنهاء الكلام ومهلة الإلغاء: يتغيّر من تبويب «تشغيل المشروع» في الواجهة ويُقرأ عند كل أمر (يسري فوراً بلا إعادة تشغيل)
TIMING_SETTINGS_FILE = os.path.join(_CONFIG_DIR, "command_timing.json")
PAUSE_RANGE, GRACE_RANGE = (0.5, 3.0), (0.0, 6.0)
# مكان النسخة القديمة (بجانب هذا الملف): نقرأ منه إن لم نجد الملف الثابت
LEGACY_TEMPLATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wake_templates.json")

ENROLL_POSITIVE = 6        # كم مرة تقول كلمة التنبيه عند التسجيل
ENROLL_SECONDS = 2.0       # نافذة كل تسجيل بالثواني
# كلمات قصيرة أخرى تُسجَّل للمقارنة فقط (ليعرف البرنامج أين تنتهي كلمتك وتبدأ غيرها)
ENROLL_NEGATIVE_WORDS = ["نعم", "لا", "تمام", "صوت", "سند", "حاضر"]

# ───── كلمة الإلغاء ─────
# تقولها بعد أمرك (أو بدلاً منه) فيُلغى الأمر فوراً قبل معالجته، فلا تنتظر Whisper. تُسجَّل بصمتها مع كلمة التنبيه.
CANCEL_WORD = "إلغاء"
ENROLL_CANCEL = True

# ───── كلمات الأوامر الصوتية ─────
# تُقال وأنت بانتظار كلمة التنبيه، تماماً مثل «ساوند». نوع الأمر ← الكلمة التي تقولها.
#   enroll: يعيد تسجيل البصمة       level: يفحص حساسية المايك (الصفارات ترشدك بدل الشاشة)
#   gui   : يفتح الواجهة ويوقف المساعد التلقائي ليتحرر المايك لها (بلا أي صفارة أو صوت)
#   speech: يقلب شرح الأمر بالصوت (speak.py): شغّال ← نغمتان صاعدتان، متوقف ← نغمتان هابطتان (زي زر الواجهة بالظبط)
#   enroll_new: يسجّل الكلمات الناقصة بس (زي python main.py --enroll-modes) من غير ما يمس باقي البصمة، ومن غير تأكيد
#   up/down: يرفع/يخفض مستوى المايك الحالي 5% (MIC_STEP_PERCENT في main.py) ويحدّث خانة «الحالي» في الواجهة فوراً
# تُسجَّل بصمتها مع بقية الكلمات في  python main.py --enroll
VOICE_COMMANDS = {"enroll": "تسجيل", "level": "حساسية", "gui": "واجهة", "speech": "الراوي", "up": "up", "down": "down", "enroll_new": "جديد"}
ENROLL_COMMAND_POSITIVE = 4    # كم مرة تسجّل كل كلمة من كلمات الأوامر
# بعد كلمة «تسجيل» ننتظر تكرارها هذه المدة للتأكيد (يمنع مسح البصمة بالخطأ). 0 = بلا تأكيد
ENROLL_CONFIRM_SECONDS = 5.0

# ───── التقاط الأمر بعد صوت التنبيه (يتوقف عند انتهاء كلامك بدل نافذة ثابتة) ─────
COMMAND_START_TIMEOUT = 6.0   # كم ثانية ننتظر بدء كلامك بعد صوت التنبيه
COMMAND_MAX_SECONDS = 12.0    # أقصى مدة للأمر كله
COMMAND_PAUSE = 1.5           # صمت بهذه المدة = انتهت جملتك (يتغيّر من الواجهة؛ نفس الرقم في gui.py TIMING_DEFAULTS)
CANCEL_GRACE_SECONDS = 2.0    # بعد انتهاء جملتك ننتظر هذه المدة: إن قلت كلمة الإلغاء يُلغى الأمر، وإلا يُعالَج (0 = بلا انتظار)

# للطريقة asr فقط
WAKE_MODEL_SIZE = "base"   # tiny | base | small (أدق وأبطأ)
WAKE_MATCH_RATIO = 0.75    # درجة التشابه المقبولة مع الكلمة (1.0 = مطابقة تامة)

# يطبع نتيجة كل عبارة يسمعها أثناء الانتظار (للتجربة فقط). الافتراضي False حتى لا يظهر شيء قبل الكلمة.
# في طريقة template يطبع «المسافة» عن بصمتك والعتبة، فتعرف كم أنت قريب من القبول.
WAKE_SHOW_HEARD = False

# الحساسية (0 إلى 1) في طريقة template، وتُطبَّق مباشرة دون إعادة التسجيل:
#   أعلى = يقبل كلمتك بسهولة أكبر (وقد يقبل كلمات مشابهة لها)، أقل = أكثر تشدداً (وقد يتجاهل كلمتك أحياناً)
WAKE_SENSITIVITY = 0.5

# صوت قصير يعني: ابدأ الكلام الآن
WAKE_BEEP = True

WAKE_RATE = 16000  # المعدل الذي يعمل عليه كل شيء هنا


# ───────────────────────── مطابقة النص (طريقة asr) ─────────────────────────
_DIACRITICS = re.compile(r"[\u064B-\u0652\u0640]")  # التشكيل والتطويل


def normalize(text: str) -> str:
    """يوحّد الكتابة للمقارنة: أحرف صغيرة، بدون تشكيل أو علامات ترقيم، وتوحيد الألف والياء والتاء المربوطة."""
    text = _DIACRITICS.sub("", text.lower())
    for src, dst in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ى", "ي"), ("ة", "ه")):
        text = text.replace(src, dst)
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())


def matches_wake_word(text: str) -> bool:
    heard = normalize(text)
    if not heard:
        return False
    tokens = heard.split()
    for wake in WAKE_WORDS:
        wake = normalize(wake)
        if not wake:
            continue
        if wake in heard:
            return True
        size = len(wake.split())
        for i in range(len(tokens) - size + 1):
            candidate = " ".join(tokens[i:i + size])
            if difflib.SequenceMatcher(None, wake, candidate).ratio() >= WAKE_MATCH_RATIO:
                return True
    return False


# ───────────────────────── الصوت → أرقام ─────────────────────────
def _resample(x, rate_in, rate_out=WAKE_RATE):
    """تحويل معدل العينات بمرشح Kaiser-sinc (audio_utils.py): دقيق حتى بداية المقطع ونهايته (عبارة «ساوند» تبدأ وسط الصوت)."""
    return audio_utils.resample(x, rate_in, rate_out)


def phrase_to_float(audio):
    """AudioData من speech_recognition ← مصفوفة float32 بمعدل 16kHz."""
    raw = np.frombuffer(audio.get_raw_data(), dtype=np.int16).astype(np.float32) / 32768.0
    return _resample(raw, audio.sample_rate)


def _looks_like_speech(x) -> bool:
    """يتجاهل الضوضاء فقط (نقرات، مروحة) حتى لا نعالج عبارات بلا كلام."""
    frame = WAKE_RATE // 50  # 20 مللي ثانية
    n = len(x) // frame
    if n < 5:
        return False
    rms = np.sqrt((x[:n * frame].reshape(n, frame) ** 2).mean(axis=1))
    loud, quiet = float(np.percentile(rms, 95)), float(np.percentile(rms, 10))
    return loud > 0.003 and loud / max(quiet, 1e-5) >= 2.0


# ───────────────────────── طريقة asr ─────────────────────────
def _is_repetitive(text: str) -> bool:
    """Whisper يهلوس أحياناً على الضوضاء بتكرار نفس الكلمات («أتمنى أن أتمنى أن...»)."""
    words = text.split()
    return len(words) >= 6 and len(set(words)) / len(words) < 0.4


def hear(model, audio) -> str:
    """يفرّغ عبارة قصيرة إلى نص بنموذج الاستماع. يرجع "" إن كانت ضوضاء فقط أو هلوسة مكررة."""
    x = phrase_to_float(audio)
    if not _looks_like_speech(x):
        return ""
    x = x / max(float(np.abs(x).max()), 1e-6) * 0.9
    segments, _ = model.transcribe(
        x,
        language="ar",
        beam_size=1,
        temperature=0.0,
        condition_on_previous_text=False,
        without_timestamps=True,
        max_new_tokens=12,  # الكلمة قصيرة: هذا يقطع حلقات التكرار بدل أن تستمر
    )
    text = "".join(segment.text for segment in segments).strip()
    return "" if _is_repetitive(text) else text


def load_wake_model(cpu_threads: int = 0):
    print(f"⏳ جاري تحميل نموذج كلمة التنبيه ({WAKE_MODEL_SIZE})... أول مرة يحتاج إنترنت لتنزيله، وبعدها يعمل بدونه")
    model = WhisperModel(WAKE_MODEL_SIZE, device="cpu", compute_type="int8", cpu_threads=cpu_threads)
    print("✅ تم تحميل نموذج كلمة التنبيه")
    return model


class AsrDetector:
    """يفرّغ العبارة بـ Whisper ويبحث عن الكلمة في النص."""

    name = "asr"

    def __init__(self, model):
        self.model = model

    def check(self, audio):
        """يرجع (هل هي كلمة التنبيه؟، وصف لما سمعه)."""
        text = hear(self.model, audio)
        if not text:
            return False, ""
        return matches_wake_word(text), f'سمعتُ: "{text}"'


# ───────────────────────── طريقة template: بصمة الصوت ─────────────────────────
def _mel(f):
    return 2595.0 * np.log10(1.0 + f / 700.0)


def _inv_mel(m):
    return 700.0 * (10.0 ** (m / 2595.0) - 1.0)


_FILTERBANK = {}


def _mel_filterbank(n_filters=26, n_fft=512, rate=WAKE_RATE, fmin=80.0, fmax=7600.0):
    key = (n_filters, n_fft, rate)
    if key not in _FILTERBANK:
        hz = _inv_mel(np.linspace(_mel(fmin), _mel(fmax), n_filters + 2))
        bins = np.floor((n_fft + 1) * hz / rate).astype(int)
        fb = np.zeros((n_filters, n_fft // 2 + 1))
        for i in range(1, n_filters + 1):
            left, center, right = bins[i - 1], bins[i], bins[i + 1]
            for k in range(left, center):
                fb[i - 1, k] = (k - left) / max(center - left, 1)
            for k in range(center, right):
                fb[i - 1, k] = (right - k) / max(right - center, 1)
        _FILTERBANK[key] = fb
    return _FILTERBANK[key]


def mfcc(x, n_mfcc=12):
    """سمات الصوت: MFCC + مشتقاتها، بعد طرح المتوسط (تقلّل أثر المايك ومستوى الصوت). شكل الناتج: (إطارات، 2×n_mfcc)."""
    frame, hop, n_fft = 400, 160, 512  # 25 مللي ثانية، خطوة 10
    if len(x) < frame + hop:
        return np.zeros((0, 2 * n_mfcc), dtype=np.float32)
    x = np.append(x[0], x[1:] - 0.97 * x[:-1])  # pre-emphasis
    n_frames = 1 + (len(x) - frame) // hop
    idx = np.arange(frame)[None, :] + hop * np.arange(n_frames)[:, None]
    power = np.abs(np.fft.rfft(x[idx] * np.hamming(frame), n_fft)) ** 2 / n_fft
    logmel = np.log(power @ _mel_filterbank().T + 1e-10)
    n_filters = logmel.shape[1]
    dct = np.cos(np.pi * (np.arange(n_mfcc)[:, None] + 1) * (2 * np.arange(n_filters)[None, :] + 1) / (2 * n_filters))
    c = logmel @ dct.T
    c = c - c.mean(axis=0)
    c = c / (c.std() + 1e-6)
    delta = np.zeros_like(c)
    if len(c) >= 3:
        delta[1:-1] = (c[2:] - c[:-2]) / 2.0
        delta[0], delta[-1] = delta[1], delta[-2]
    return np.hstack([c, delta]).astype(np.float32)


def trim_speech(x):
    """يقصّ الصمت من طرفي العبارة بحسب الطاقة. يرجع None إن لم يوجد كلام واضح فوق الضوضاء."""
    frame, hop = 320, 160  # 20 مللي ثانية، خطوة 10
    if len(x) < frame * 3:
        return None
    n = 1 + (len(x) - frame) // hop
    idx = np.arange(frame)[None, :] + hop * np.arange(n)[:, None]
    rms = np.sqrt((x[idx] ** 2).mean(axis=1))
    noise, top = float(np.percentile(rms, 10)), float(np.percentile(rms, 95))
    if top < 0.004 or top < 3 * max(noise, 1e-4):
        return None
    active = np.where(rms > noise + 0.25 * (top - noise))[0]
    if len(active) == 0:
        return None
    start = max(0, active[0] - 4) * hop
    end = min(len(x), (active[-1] + 4) * hop + frame)
    return x[start:end]


def features_from_audio(audio, x=None):
    """AudioData ← سمات الكلمة (أو None إن لم يوجد كلام واضح/كان قصيراً جداً). x: العبارة محوّلة جاهزة (phrase_to_float) لو حسبتها قبل كده."""
    segment = trim_speech(phrase_to_float(audio) if x is None else x)
    if segment is None:
        return None
    feats = mfcc(segment)
    return feats if len(feats) >= 15 else None  # 15 إطاراً = 0.15 ثانية على الأقل


def speech_shape(x):
    """شكل العبارة: (إطارات فيها صوت بشري دوري، هل الكلمة معزولة بصمت من الناحيتين؟).
    إطار «بشري» = فيه نغمة دورية بين 80 و400 هرتز (حروف العلة). النقرات والهسيس والدوشة ما فيهاش دورية، فبترجع 0 إطار.
    «معزولة» = أول وآخر ISOLATION_EDGE_FRAMES إطار هادئين: لو الكلام ماسك في طرف العبارة يبقى اتقطع من كلام متواصل."""
    frame, hop = 400, 160  # 25 مللي ثانية، خطوة 10
    if len(x) < frame + hop * 2:
        return 0, False
    n = 1 + (len(x) - frame) // hop
    frames = x[np.arange(frame)[None, :] + hop * np.arange(n)[:, None]]
    rms = np.sqrt((frames ** 2).mean(axis=1))
    noise, top = float(np.percentile(rms, 10)), float(np.percentile(rms, 95))
    if top < 0.004 or top < 3 * max(noise, 1e-4):
        return 0, False
    active = rms > noise + 0.25 * (top - noise)
    idx = np.where(active)[0]
    if len(idx) == 0:
        return 0, False
    isolated = bool(idx[0] >= ISOLATION_EDGE_FRAMES and idx[-1] <= n - 1 - ISOLATION_EDGE_FRAMES)
    seg = frames[idx[0]:idx[-1] + 1]
    power = np.abs(np.fft.rfft(seg, 1024, axis=1)) ** 2
    ac = np.fft.irfft(power, 1024, axis=1)[:, :frame]  # الارتباط الذاتي لكل إطار
    lags = np.arange(40, 201)  # 16000/400 .. 16000/80
    unbiased = ac[:, lags] * (frame / (frame - lags))[None, :]  # تصحيح التناقص الطبيعي مع الإزاحة
    peak = unbiased.max(axis=1) / np.maximum(ac[:, 0], 1e-12)
    voiced = int(np.sum((peak >= VOICING_MIN) & active[idx[0]:idx[-1] + 1]))
    return voiced, isolated


def dtw(a, b, band=0.35):
    """مسافة DTW بين سلسلتين من السمات (أصغر = أشبه)، مقسومة على طول المسار."""
    n, m = len(a), len(b)
    cost = np.sqrt(((a[:, None, :] - b[None, :, :]) ** 2).sum(axis=2)).tolist()
    w = max(int(band * max(n, m)), abs(n - m)) + 1
    inf = float("inf")
    prev = [inf] * (m + 1)
    prev[0] = 0.0
    for i in range(1, n + 1):
        cur = [inf] * (m + 1)
        row = cost[i - 1]
        for j in range(max(1, i - w), min(m, i + w) + 1):
            best = prev[j - 1]
            if prev[j] < best:
                best = prev[j]
            if cur[j - 1] < best:
                best = cur[j - 1]
            cur[j] = row[j - 1] + best
        prev = cur
    return prev[m] / (n + m)


class TemplateDetector:
    """يقارن كل عبارة ببصمة صوتك (عدة تسجيلات للكلمة). القرار: أقرب بصمة أقل من العتبة.
    العتبة تقع بين «أبعد تسجيلين لكلمتك عن بعض» و«أقرب كلمة مختلفة»، وتتحرك بحسب WAKE_SENSITIVITY."""

    name = "template"

    def __init__(self, templates, stats, word="", mic=""):
        self.templates = [np.asarray(t, dtype=np.float32) for t in templates]
        self.stats = stats
        self.word = word
        self.mic = mic
        self.sens = None  # None = WAKE_SENSITIVITY العامة؛ WakeListener يضبطها من إعدادات الواجهة (ساوند/أوامر)
        median = float(np.median([len(t) for t in self.templates]))
        self.min_frames, self.max_frames = 0.6 * median, 1.6 * median  # عبارة بطول مختلف كثيراً ليست الكلمة

    @property
    def threshold(self) -> float:
        s = self.stats
        sensitivity = min(max(WAKE_SENSITIVITY if self.sens is None else self.sens, 0.0), 1.0)
        if s.get("separable", True):
            return s["pos_ref"] + sensitivity * (s["neg_min"] - s["pos_ref"])
        # الكلمة تشبه كلمات أخرى: نبدأ من وسط تسجيلاتك (مش من أبعدها) فتفضل العتبة قريبة من كلمتك (0.5 = المنتصف زي الأول)
        return s["median_pos"] + sensitivity * (s["neg_min"] - s["median_pos"])

    def distance(self, feats) -> float:
        return min(dtw(feats, t) for t in self.templates)

    def check(self, audio):
        """يرجع (هل هي كلمة التنبيه؟، وصف المسافة). العبارات التي لا تشبه الكلمة في الطول تُرفض قبل أي حساب."""
        feats = features_from_audio(audio)
        if feats is None or not (self.min_frames <= len(feats) <= self.max_frames):
            return False, ""
        d = self.distance(feats)
        return d < self.threshold, f"المسافة {d:.2f} (العتبة {self.threshold:.2f})"

    def score(self, audio, feats=None):
        """يرجع (نسبة المسافة إلى العتبة، وصف) — أقل من 1 = مقبولة، وكلما صغرت كانت أقرب لبصمتك.
        (None، \"\") إن لم تشبه العبارة الكلمة في الطول. تُستعمل للمفاضلة بين كلمة التنبيه وكلمات الأوامر.
        feats: لو حسبت سمات العبارة قبل كده (features_from_audio) مرّرها فمتتحسبش تاني لكل كاشف."""
        if feats is None:
            feats = features_from_audio(audio)
        if feats is None or not (self.min_frames <= len(feats) <= self.max_frames):
            return None, ""
        d = self.distance(feats)
        return d / max(self.threshold, 1e-6), f"المسافة {d:.2f} (العتبة {self.threshold:.2f})"

    @classmethod
    def from_enrollment(cls, positives, negatives, word="", mic=""):
        """يحسب الإحصاءات من بياناتك: أبعد تسجيلين لكلمتك عن بعض، مقابل أقرب كلمة مختلفة إلى بصمتك."""
        pos_d = [min(dtw(p, q) for j, q in enumerate(positives) if j != i) for i, p in enumerate(positives)]
        neg_d = [min(dtw(n, p) for p in positives) for n in negatives] or [max(pos_d) * 2.0]
        stats = {
            "pos_ref": float(max(pos_d)),
            "median_pos": float(np.median(pos_d)),
            "neg_min": float(min(neg_d)),
            "separable": bool(min(neg_d) > max(pos_d)),
            "frames": [int(len(p)) for p in positives],
        }
        return cls(positives, stats, word=word, mic=mic)

    def to_dict(self):
        return {
            "word": self.word,
            "mic": self.mic,
            "stats": self.stats,
            "templates": [np.round(t, 4).tolist() for t in self.templates],
        }

    @classmethod
    def from_dict(cls, data):
        stats = data["stats"]
        for key in ("pos_ref", "median_pos", "neg_min"):
            float(stats[key])
        return cls(data["templates"], stats, word=data.get("word", ""), mic=data.get("mic", ""))

    # اختصارات لكاشف واحد (الاستعمال العادي عبر save_detectors / load_detectors أدناه)
    def save(self, path):
        save_detectors(self, None, path)

    @classmethod
    def load(cls, path):
        return load_detectors(path)[0]


def save_detectors(wake, cancel=None, path=None, extras=None):
    """يحفظ بصمة كلمة التنبيه (وكلمة الإلغاء وكلمات الأوامر إن وُجدت) في ملف واحد.
    النسخة السابقة تُحفظ بجانبه باسم .bak قبل الكتابة، فلا تضيع بصمتك إن أُعيد التسجيل بالخطأ."""
    path = path or WAKE_TEMPLATE_FILE
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if os.path.exists(path):
        try:
            shutil.copy2(path, path + ".bak")
        except OSError:
            pass
    data = {"version": 3, "wake": wake.to_dict(), "cancel": cancel.to_dict() if cancel is not None else None,
            "extras": {kind: det.to_dict() for kind, det in (extras or {}).items()}}
    tmp = f"{path}.tmp"  # نكتب في ملف مؤقت ثم نبدّل: لو الواجهة قفلت التسجيل لحظة الحفظ ما يتلفش ملف البصمة
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def load_detectors(path=None):
    """يرجع (كاشف الكلمة، كاشف الإلغاء)؛ أيٌّ منهما قد يكون None.
    يقرأ الملف الثابت أولاً ثم النسخة القديمة بجانب الكود. الملف التالف يُتجاهل مع تحذير."""
    for candidate in ([path] if path else [WAKE_TEMPLATE_FILE, LEGACY_TEMPLATE_FILE]):
        try:
            with open(candidate, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            continue
        except (ValueError, OSError) as error:
            print(f"⚠️ ملف البصمة {candidate} تالف ({error}). سنسجّلها من جديد.")
            continue
        try:
            if "wake" in data:  # الإصدار 3: كلمة التنبيه + الإلغاء
                wake = TemplateDetector.from_dict(data["wake"])
                cancel = TemplateDetector.from_dict(data["cancel"]) if data.get("cancel") else None
            else:  # الإصدار 2: كلمة التنبيه فقط
                wake, cancel = TemplateDetector.from_dict(data), None
            return wake, cancel
        except (KeyError, ValueError, TypeError) as error:
            print(f"⚠️ ملف البصمة {candidate} من نسخة قديمة أو ناقص ({error}). سنسجّلها من جديد.")
    return None, None


def load_extra_detectors(path=None):
    """يرجع {نوع الأمر: كاشف} لكلمات الأوامر المسجّلة (VOICE_COMMANDS). فارغ إن لم تُسجَّل بعد."""
    for candidate in ([path] if path else [WAKE_TEMPLATE_FILE, LEGACY_TEMPLATE_FILE]):
        try:
            with open(candidate, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        found = {}
        for kind, raw in (data.get("extras") or {}).items():
            mode = mic_modes.mode_of(kind)
            if kind not in VOICE_COMMANDS and not (mode and mic_modes.find_mode(mode)):
                continue
            try:
                found[kind] = TemplateDetector.from_dict(raw)
            except (KeyError, ValueError, TypeError):
                pass
        return found
    return {}


def kind_label(kind: str) -> str:
    """اسم مقروء لمفتاح الكلمة الصوتية: «وضع المترو» أو كلمة الأمر نفسها."""
    mode = mic_modes.mode_of(kind)
    return f"وضع {mode}" if mode else VOICE_COMMANDS.get(kind, kind)


def merge_audio(phrases):
    """يدمج عدة عبارات (AudioData) في تسجيل واحد."""
    if len(phrases) == 1:
        return phrases[0]
    first = phrases[0]
    return sr.AudioData(b"".join(p.get_raw_data() for p in phrases), first.sample_rate, first.sample_width)


# ───────────────────────── المايك: يُفتح مرة واحدة ─────────────────────────
def open_microphone(mic_index=None):
    """sr.Microphone بالرقم المطلوب؛ إن لم يكن الرقم موجوداً الآن نستخدم المايك الافتراضي مع رسالة واضحة.
    أرقام الأجهزة قد تتغيّر بين تشغيل وآخر (وصل/فصل جهاز، أو انشغال الكرت)."""
    if mic_index is not None:
        try:
            return sr.Microphone(device_index=mic_index)
        except (AssertionError, OSError) as error:
            _warn_mic_fallback(mic_index, error)
    return sr.Microphone()


def _warn_mic_fallback(mic_index, error):
    print(f"⚠️ المايك رقم {mic_index} غير متاح الآن ({error}).")
    print("   سأستخدم المايك الافتراضي. لمعرفة الأرقام الحالية:")
    print("   python -c \"import speech_recognition as sr; print(*enumerate(sr.Microphone.list_microphone_names()), sep='\\n')\"")


def mic_name(source) -> str:
    try:
        pa = source.audio
        if source.device_index is not None:
            info = pa.get_device_info_by_index(source.device_index)
        else:
            info = pa.get_default_input_device_info()
        return f"{info['name']} @ {int(info['defaultSampleRate'])} Hz"
    except Exception:
        return "غير معروف"


class WakeListener:
    """يفتح المايك مرة واحدة ويبقيه مفتوحاً طوال التشغيل: ينتظر كلمة التنبيه ثم يسجّل الأمر على المجرى نفسه.
    لا نغلق المايك بين الأوامر لأن إعادة فتحه تفشل أحياناً (أجهزة hw حصرية، وأرقام تتغيّر بعد الإغلاق).

        with WakeListener(detector, mic_index) as listener:
            listener.wait()                                  # حتى تُسمع الكلمة
            text = voice.record_and_transcribe(source=listener.source)
    """

    def __init__(self, detector=None, mic_index=None, cancel_detector=None, command_detectors=None):
        self.command_detectors = dict(command_detectors or {})  # {"enroll": كاشف, "level": كاشف}
        self.matched_kind = "wake"  # ما سمعه آخر wait(): "wake" أو أحد مفاتيح VOICE_COMMANDS
        self.key_triggered = False  # آخر wait() رجع بسبب اختصار كيبورد (shortcuts.py) مش بسبب كلمة صوتية
        self.detector = detector  # AsrDetector أو TemplateDetector (أو None قبل تسجيل البصمة)
        self.cancel_detector = cancel_detector  # TemplateDetector لكلمة الإلغاء (أو None إن لم تُسجَّل)
        self.mic_index = mic_index
        self.source = None
        self._mic = None
        self.recognizer = sr.Recognizer()
        self.recognizer.pause_threshold = 0.6        # نهاية العبارة بعد 0.6 ثانية صمت
        self.recognizer.non_speaking_duration = 0.4
        self.recognizer.phrase_threshold = 0.2
        self._near = {}  # {الكلمة: وقت آخر عبارة قريبة منها ما عدّتش} للمحاولة التانية (ساوند، الإلغاء، الأوامر، الأوضاع)
        self._retry_ranges = (WAKE_NEAR_MISS_RATIO, COMMAND_NEAR_MISS_RATIO)
        self._noise_adjusted = False  # القياس الأولي لضوضاء الغرفة (مرة واحدة، مش مع كل wait: كان بيضيّع نص ثانية من كلامك)

    def __enter__(self):
        mic = open_microphone(self.mic_index)
        try:
            self.source = mic.__enter__()
        except OSError as error:
            if self.mic_index is None:
                raise
            _warn_mic_fallback(self.mic_index, error)
            mic = sr.Microphone()
            self.source = mic.__enter__()
        self._mic = mic
        return self

    def __exit__(self, *exc_info):
        self.source = None
        return self._mic.__exit__(*exc_info)

    def flush(self) -> None:
        """يتخلص من الصوت المتراكم في مخزن المايك أثناء المعالجة (صدى الكلمة أو الأمر السابق أو صوت التنبيه)."""
        try:
            stream = self.source.stream.pyaudio_stream
            available = stream.get_read_available()
            if available > 0:
                stream.read(available, exception_on_overflow=False)
        except Exception:
            pass

    def apply_detection_settings(self) -> None:
        """يضبط تساهل كل كاشف من إعدادات الواجهة (تُقرأ مع كل استماع فتسري فوراً بلا إعادة تشغيل)."""
        wake_sens, command_sens = detection_settings()
        for det in (self.detector, self.cancel_detector):
            if isinstance(det, TemplateDetector):
                det.sens = wake_sens
        for det in self.command_detectors.values():
            if isinstance(det, TemplateDetector):
                det.sens = command_sens

    def _own_sound_echo(self, audio) -> bool:
        """True لو العبارة بدأت وقت (أو بعد لحظات من) صوت صدر من البرنامج نفسه: صدى صفارة أو كلام ديف، فنتجاهلها."""
        try:
            seconds = len(audio.frame_data) / float(audio.sample_rate * audio.sample_width)
        except Exception:
            return False
        speech_start = time.time() - seconds + self.recognizer.non_speaking_duration
        return speech_start < sound_clock.last_end() + DEAF_AFTER_SOUND

    @staticmethod
    def _shape_ok(shape) -> bool:
        voiced, isolated = shape
        return voiced >= MIN_VOICED_FRAMES and isolated

    def _wake_score(self, audio, feats):
        """(هل هي «ساوند»؟ بالعتبة العادية، نسبتها، وصف). المحاولة التانية (لكل الكلمات) بتتقرر بعدها في _retry_accepts."""
        if not isinstance(self.detector, TemplateDetector):
            matched, info = self.detector.check(audio)
            return matched, (0.0 if matched else None), info
        ratio, info = self.detector.score(audio, feats)
        return (ratio is not None and ratio < 1.0), ratio, info

    def _retry_accepts(self, kind) -> bool:
        """المحاولة التانية لأي كلمة: عبارة «قريبة» منها (لسه ما عدّتش العتبة) وقبلها عبارة قريبة من نفس الكلمة بأقل من
        WAKE_RETRY_SECONDS ← التانية تتقبل. العبارة القريبة الأولى بتتسجّل بس ومتتنفّذش."""
        now = time.monotonic()
        previous = self._near.get(kind)
        if previous is not None and now - previous < WAKE_RETRY_SECONDS:
            self._near.pop(kind, None)
            return True
        self._near[kind] = now
        return False

    def _log_trigger(self, kind, ratio, rivals, audio, shape, retry=False) -> None:
        """سطر في السجل + حفظ العبارة الصوتية لتفعيل كلمة أمر أو وضع، علشان لو اتفعّل غلط تعرف إيه اللي اتلقط."""
        others = sorted((r, k) for r, k in rivals if k != kind)[:1]
        rival = f" | أقرب منافس: {kind_label(others[0][1])} {others[0][0]:.2f}" if others else ""
        tag = " (محاولة تانية قريبة)" if retry else ""
        print(f"   🔎 {kind_label(kind)}: نسبة {ratio:.2f} (أقل = أقرب لبصمتك){tag} | صوت بشري {shape[0]} إطار{rival}", flush=True)
        if not TRIGGER_DUMP:
            return
        try:
            os.makedirs(TRIGGER_DIR, exist_ok=True)
            name = re.sub(r"[^\w-]", "_", kind)
            path = os.path.join(TRIGGER_DIR, f"{time.strftime('%Y%m%d-%H%M%S')}_{name}_{ratio:.2f}.wav")
            with open(path, "wb") as f:
                f.write(audio.get_wav_data())
            old = sorted(os.listdir(TRIGGER_DIR))[:-TRIGGER_KEEP]
            for item in old:
                os.remove(os.path.join(TRIGGER_DIR, item))
        except Exception:
            pass

    def wait(self) -> str:
        """يبقى يستمع حتى تُسمع كلمة التنبيه ويرجع وصفاً لما سمعه (Ctrl+C للإيقاف)."""
        self.flush()
        if not self._noise_adjusted:  # مرة واحدة: بعدها الطاقة بتتأقلم لوحدها أثناء الاستماع من غير ما نصمّ ودنك
            self.recognizer.adjust_for_ambient_noise(self.source, duration=0.5)
            self._noise_adjusted = True
        self.apply_detection_settings()
        self._retry_ranges = retry_settings()  # من إعدادات الواجهة (وتسري فوراً)
        self._near.clear()
        while True:
            key = shortcuts.pop_fresh(exclude=("cancel",))  # اختصار كيبورد جاي من الواجهة أو trigger.py: زي ما قلت الكلمة بالظبط
            if key:
                self.matched_kind, self.key_triggered = key, True
                return f"⌨️ {shortcuts.accel_of(key) or key}"
            self.key_triggered = False
            try:
                with shortcuts.interruptible():  # ضغطة اختصار بتقطع الاستماع فوراً ونرجع نشوفها (الصوت نفسه ما اتغيّرش)
                    audio = self.recognizer.listen(self.source, phrase_time_limit=3)
            except shortcuts.KeyTrigger:
                continue
            if self._own_sound_echo(audio):
                if WAKE_SHOW_HEARD:
                    print("   🔇 تجاهلت عبارة بدأت مع صوت صدر من البرنامج نفسه (صدى)")
                continue
            x = phrase_to_float(audio)
            feats = features_from_audio(audio, x)
            matched, wake_ratio, info = self._wake_score(audio, feats)
            if WAKE_SHOW_HEARD and info:
                print(f"   👂 {info}")
            wake_near, command_near = self._retry_ranges
            if not self.command_detectors:
                if not matched and wake_ratio is not None and wake_ratio < wake_near and self._retry_accepts("wake"):
                    matched, info = True, f"{info} — محاولة تانية قريبة"
                if matched:
                    self._near.pop("wake", None)
                    self.matched_kind = "wake"
                    return info or WAKE_WORDS[0]
                continue
            # كلمة التنبيه وكلمات الأوامر: يفوز الأقرب إلى بصمته (نسبة المسافة إلى العتبة الأصغر)
            best = (wake_ratio if wake_ratio is not None else 0.0, "wake", info or WAKE_WORDS[0]) if matched else None
            shape = speech_shape(x) if feats is not None else (0, False)
            rivals = []
            if self._shape_ok(shape):
                for kind, det in self.command_detectors.items():
                    ratio, cinfo = det.score(audio, feats)
                    if WAKE_SHOW_HEARD and cinfo:
                        print(f"   🎛️ {kind_label(kind)}: {cinfo}")
                    if ratio is None:
                        continue
                    rivals.append((ratio, kind))
                    if ratio < 1.0 and (best is None or ratio < best[0]):
                        best = (ratio, kind, cinfo or kind_label(kind))
            elif WAKE_SHOW_HEARD and feats is not None:
                print(f"   🛑 كلمات الأوامر اتجاهلت: صوت بشري {shape[0]} إطار (المطلوب {MIN_VOICED_FRAMES}) | "
                      f"{'معزولة' if shape[1] else 'مش معزولة بصمت: كلام متواصل أو نقرة في الطرف'}")
            retried = False
            if best is None:
                # المحاولة التانية: أقرب كلمة (واحدة بس) لو قريبة منها العبارة دي ولسه ما عدّتش. «ساوند» والإلغاء نطاقها أوسع، والأوامر
                # والأوضاع أضيق ولازم تكون عدّت فلتر الصوت البشري والعزلة (rivals مش بتتملي غير لو عدّت)
                pool = []
                if wake_ratio is not None and 1.0 <= wake_ratio < wake_near:
                    pool.append((wake_ratio, "wake", info or WAKE_WORDS[0]))
                pool += [(r, k, kind_label(k)) for r, k in rivals if 1.0 <= r < command_near]
                if pool:
                    near = min(pool)
                    if self._retry_accepts(near[1]):
                        best, retried = (0.99, near[1], f"{near[2]} — محاولة تانية قريبة"), True
            if best:
                self.matched_kind = best[1]
                self._near.pop(best[1], None)
                if best[1] != "wake":
                    self._log_trigger(best[1], best[0], rivals, audio, shape, retry=retried)
                return best[2]

    def confirm(self, kind, seconds) -> bool:
        """ينتظر `seconds` ثانية أن تكرر كلمة الأمر نفسها (تأكيد). True إن كررتها، False إن لم تفعل."""
        if seconds <= 0:
            return True
        if self.key_triggered:  # الأمر جه باختصار: التأكيد بضغط الاختصار تاني
            return shortcuts.wait_for(kind, seconds)
        det = self.command_detectors.get(kind)
        if det is None:
            return True
        self.apply_detection_settings()
        self.flush()
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                audio = self.recognizer.listen(self.source, timeout=max(0.5, deadline - time.time()), phrase_time_limit=3)
            except sr.WaitTimeoutError:
                return False
            if self._own_sound_echo(audio):
                continue
            if not self._shape_ok(speech_shape(phrase_to_float(audio))):
                continue
            ratio, _ = det.score(audio)
            if ratio is not None and ratio < 1.0:
                return True
        return False

    def _cancel_check(self, audio):
        """كلمة الإلغاء مع المحاولة التانية: «إلغاء» اتقالت قريبة وما اتلقطتش، وقلتها تاني في الـ8 ثواني دي ← تتقبل التانية."""
        detector = self.cancel_detector
        if not isinstance(detector, TemplateDetector):
            return detector.check(audio)
        ratio, info = detector.score(audio)
        if ratio is None:
            return False, ""
        if ratio < 1.0:
            self._near.pop("cancel", None)
            return True, info
        if ratio < self._retry_ranges[0] and self._retry_accepts("cancel"):
            return True, f"{info} — محاولة تانية قريبة"
        return False, info

    def capture_command(self):
        """يلتقط أمرك بعد صوت التنبيه على المايك المفتوح نفسه. يرجع (AudioData أو None، الحالة):
            "ok"        التقطنا أمراً (يتوقف عند انتهاء كلامك، لا بعد نافذة ثابتة)
            "cancelled" قلت كلمة الإلغاء: نرجع فوراً قبل أي معالجة
            "timeout"   لم تبدأ الكلام خلال COMMAND_START_TIMEOUT
        إن كانت كلمة الإلغاء مسجّلة ننتظر CANCEL_GRACE_SECONDS بعد انتهاء جملتك لنرى هل ستلغيها."""
        recognizer = self.recognizer
        previous_pause = recognizer.pause_threshold
        pause, grace = command_timing()  # من إعدادات الواجهة (أو القيم الافتراضية): تُقرأ مع كل أمر
        recognizer.pause_threshold = max(pause, recognizer.non_speaking_duration)
        started = time.time()
        phrases = []
        timeout = COMMAND_START_TIMEOUT
        shortcuts.clear("cancel")  # ضغطة إلغاء قديمة (قبل التسجيل) ما تلغيش أمرك
        self._near.pop("cancel", None)
        self._retry_ranges = retry_settings()
        try:
            while True:
                remaining = COMMAND_MAX_SECONDS - (time.time() - started)
                if remaining < 1.0:
                    break
                try:
                    with shortcuts.interruptible():
                        audio = recognizer.listen(self.source, timeout=timeout, phrase_time_limit=remaining)
                except sr.WaitTimeoutError:
                    break
                except shortcuts.KeyTrigger:
                    if shortcuts.pop_fresh({"cancel"}):  # اختصار الإلغاء = قول «إلغاء»
                        return None, "cancelled"
                    continue
                if self.cancel_detector is not None:
                    matched, info = self._cancel_check(audio)
                    if WAKE_SHOW_HEARD and info:
                        print(f"   🚫 {info}")
                    if matched:
                        return None, "cancelled"
                phrases.append(audio)
                if self.cancel_detector is None or grace <= 0:
                    break
                if len(phrases) == 1:
                    print(f"🎧 سمعت أمرك... قل «{CANCEL_WORD}» لإلغائه (أنتظر {grace:g} ث)")
                    robot_signal.send("grace", f"سمعتك. قول «{CANCEL_WORD}» لو غلطت", f"هستنى {grace:g} ثانية وبعدين أنفّذ")
                timeout = grace  # عبارة أخرى: إلغاء، أو تكملة للأمر فتُضاف إليه
        finally:
            recognizer.pause_threshold = previous_pause
        if not phrases:
            return None, "timeout"
        return merge_audio(phrases), "ok"


# ───────────────────────── تسجيل البصمة ─────────────────────────
def detection_settings():
    """(تساهل «ساوند» والإلغاء، تساهل كلمات الأوامر والأوضاع): من detect_settings.json لو موجود، وإلا DETECT_DEFAULTS."""
    values = dict(DETECT_DEFAULTS)
    try:
        with open(DETECT_SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        for key in values:
            value = saved.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                values[key] = min(max(float(value), 0.0), 1.0)
    except (OSError, ValueError, AttributeError):
        pass
    return values["wake"], values["command"]


def retry_settings():
    """(نطاق المحاولة التانية لـ«ساوند» والإلغاء، نطاقها للأوامر والأوضاع): من detect_settings.json لو موجود، وإلا الثوابت فوق.
    الرقم = أكبر نسبة (المسافة ÷ العتبة) لعبارة «قريبة» تتحسب محاولة أولى؛ 1.0 = المحاولة التانية مقفولة."""
    values = {"wake_retry": WAKE_NEAR_MISS_RATIO, "command_retry": COMMAND_NEAR_MISS_RATIO}
    try:
        with open(DETECT_SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        for key in values:
            value = saved.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                values[key] = min(max(float(value), RETRY_RANGE[0]), RETRY_RANGE[1])
    except (OSError, ValueError, AttributeError):
        pass
    return values["wake_retry"], values["command_retry"]


def enroll_counts():
    """(مرات كلمة التنبيه والإلغاء، مرات كل كلمة أمر): من enroll_settings.json لو موجود، وإلا القيم الافتراضية فوق."""
    values = {"wake": ENROLL_POSITIVE, "commands": ENROLL_COMMAND_POSITIVE}
    try:
        with open(ENROLL_SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        for key in values:
            if isinstance(saved.get(key), int) and not isinstance(saved.get(key), bool):
                values[key] = min(max(saved[key], ENROLL_COUNT_MIN), ENROLL_COUNT_MAX)
    except (OSError, ValueError, AttributeError):
        pass
    return values["wake"], values["commands"]


def command_timing():
    """(الصمت اللي ينهي جملتك بالثواني، مهلة الإلغاء/التكملة بالثواني): من command_timing.json لو موجود، وإلا COMMAND_PAUSE و CANCEL_GRACE_SECONDS."""
    values = {"pause": COMMAND_PAUSE, "grace": CANCEL_GRACE_SECONDS}
    ranges = {"pause": PAUSE_RANGE, "grace": GRACE_RANGE}
    try:
        with open(TIMING_SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        for key in values:
            value = saved.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                values[key] = min(max(float(value), ranges[key][0]), ranges[key][1])
    except (OSError, ValueError, AttributeError):
        pass
    return values["pause"], values["grace"]


def _collect(listener, count, prompt):
    """يسجّل `count` عينة، كل واحدة بنافذة ENROLL_SECONDS، ويعيد المحاولة إن لم يُسمع كلام واضح."""
    samples = []
    for k in range(count):
        for attempt in range(3):
            print(f"\n🎙️ ({k + 1}/{count}) {prompt(k)}")
            beep()
            listener.flush()
            audio = listener.recognizer.record(listener.source, duration=ENROLL_SECONDS)
            feats = features_from_audio(audio)
            if feats is not None:
                samples.append(feats)
                break
            print("   ⚠️ لم أسمع كلاماً واضحاً، أعد المحاولة بصوت أعلى وأقرب.")
        else:
            raise RuntimeError("لم أستطع التقاط صوتك أثناء التسجيل: تأكد من المايك ثم أعد  python main.py --enroll")
    return samples


def _describe(detector, label):
    st = detector.stats
    print(f"   {label}: أبعد تسجيلين لكلمتك عن بعض {st['pos_ref']:.2f} | أقرب كلمة مختلفة {st['neg_min']:.2f} | العتبة {detector.threshold:.2f}")
    if not st["separable"]:
        print("      ⚠️ تشبه كلمات أخرى في الصوت (أو اختلفت نبرتك بين التسجيلات): أعد  python main.py --enroll  بنبرة ثابتة،")
        print("         أو اختر كلمة أطول من مقطعين.")


def enroll(listener, word=None, cancel_word=None):
    """يسجّل بصمة كلمة التنبيه وكلمة الإلغاء (دقيقتان تقريباً) ويحفظهما في WAKE_TEMPLATE_FILE.
    يرجع (كاشف الكلمة، كاشف الإلغاء أو None)."""
    word = word or WAKE_WORDS[0]
    cancel_word = (cancel_word or CANCEL_WORD) if ENROLL_CANCEL else None
    print("\n" + "=" * 50)
    print("تسجيل بصمة صوتك للكلمات")
    print("=" * 50)
    print(f"بعد كل صوت تنبيه قل الكلمة المطلوبة بصوتك المعتاد ومن مكانك المعتاد أمام المايك، وبنبرة واحدة كل مرة.")
    n_wake, n_command = enroll_counts()
    command_words = {**VOICE_COMMANDS, **mic_modes.voice_words()} if n_command > 0 else {}  # الأوامر + أسماء أوضاع المايك
    print(f"سنسجّل «{word}» {n_wake} مرات" + (f"، ثم «{cancel_word}» {n_wake} مرات" if cancel_word else "")
          + (f"، ثم كلمات الأوامر {' و'.join('«' + w + '»' for w in command_words.values())}"
             f" ({n_command} مرات لكل كلمة)" if command_words else "")
          + "، ثم بضع كلمات قصيرة أخرى للمقارنة.")
    print("(لو غلطت في الكلام: اضغط «إعادة من الأول» في الواجهة أو Ctrl+C. بصمتك القديمة ما تتغيّر غير لما التسجيل يخلص كله.)")

    wake_samples = _collect(listener, n_wake, lambda k: f"قل الآن: «{word}»")
    cancel_samples = []
    if cancel_word:
        print(f"\n— الآن كلمة الإلغاء «{cancel_word}» (تقولها لإلغاء أمر قلته خطأً) —")
        cancel_samples = _collect(listener, n_wake, lambda k: f"قل الآن: «{cancel_word}»")
    extras_samples = {}
    if command_words:
        print(f"\n— الآن كلمات الأوامر {' و'.join('«' + w + '»' for w in command_words.values())}"
              f" ({n_command} مرات لكل كلمة) —")
        for kind, w in command_words.items():
            extras_samples[kind] = _collect(listener, n_command, lambda k, w=w: f"قل الآن: «{w}»")
    print("\n— الآن كلمات أخرى للمقارنة فقط —")
    others = _collect(
        listener, len(ENROLL_NEGATIVE_WORDS),
        lambda k: f"قل كلمة أخرى (للمقارنة): «{ENROLL_NEGATIVE_WORDS[k]}»",
    )

    mic = mic_name(listener.source)
    groups = {"wake": wake_samples, "cancel": cancel_samples, **extras_samples}

    def rivals(own):  # كل ما عدا كلمتك: الكلمات المقارِنة + بصمات الكلمات الأخرى
        return others + [s for name, group in groups.items() if name != own for s in group]

    wake = TemplateDetector.from_enrollment(wake_samples, rivals("wake"), word=word, mic=mic)
    cancel = (TemplateDetector.from_enrollment(cancel_samples, rivals("cancel"), word=cancel_word, mic=mic)
              if cancel_samples else None)
    extras = {kind: TemplateDetector.from_enrollment(group, rivals(kind), word=command_words[kind], mic=mic)
              for kind, group in extras_samples.items()}
    save_detectors(wake, cancel, extras=extras)
    listener.command_detectors = extras  # يعمل فوراً دون إعادة تشغيل البرنامج

    print(f"\n✅ تم حفظ البصمة في {WAKE_TEMPLATE_FILE}")
    _describe(wake, f"كلمة التنبيه «{word}»")
    if cancel:
        _describe(cancel, f"كلمة الإلغاء «{cancel_word}»")
    for kind, det in extras.items():
        _describe(det, f"كلمة الأمر «{command_words[kind]}»")
    print("   إن تجاهل كلمتك كثيراً ارفع WAKE_SENSITIVITY، وإن التقط كلاماً آخر اخفضها (دون إعادة التسجيل).")
    return wake, cancel


def enroll_modes(listener, only_missing: bool = True):
    """يسجّل نطق أسماء أوضاع المايك فقط (دون إعادة تسجيل «ساوند» وباقي الكلمات) ويدمجها في ملف البصمة.
    only_missing=True: الأوضاع التي لا نطق مسجّلاً لها فقط. يرجع {مفتاح الوضع: كاشف} لكل أوضاعك المسجّلة."""
    wake, cancel = load_detectors()
    if wake is None:
        raise RuntimeError("سجّل بصمة كلمة التنبيه أولاً:  python main.py --enroll")
    extras = load_extra_detectors()
    # الكلمات الناقصة فقط: كلمات الأوامر (مثل «واجهة») + أسماء أوضاع المايك
    words = {**VOICE_COMMANDS, **mic_modes.voice_words()}
    todo = {kind: name for kind, name in words.items() if not only_missing or kind not in extras}
    if not todo:
        print("\nكل الكلمات الصوتية مسجّل نطقها بالفعل. أضف وضعاً من الواجهة (أو  mic_modes.add_mode) ثم أعد هذا الأمر.")
        return extras
    names = " و".join(f"«{n}»" for n in todo.values())
    print("\n" + "=" * 50)
    print("تسجيل الكلمات الصوتية الناقصة")
    print("=" * 50)
    print(f"بعد كل صوت تنبيه قل اسم الوضع المطلوب بصوتك المعتاد ومن مكانك المعتاد: {names}")
    n_command = enroll_counts()[1]
    print(f"\n— الآن كلمات الأوامر {names} ({n_command} مرات لكل كلمة) —")
    print("(لو غلطت في الكلام: اضغط «إعادة من الأول» في الواجهة أو Ctrl+C. بصمتك القديمة ما تتغيّر غير لما التسجيل يخلص.)")
    samples = {kind: _collect(listener, n_command, lambda k, w=name: f"قل الآن: «{w}»") for kind, name in todo.items()}

    # الكلمات المقارِنة: قوالب كلماتك المسجّلة سابقاً + عينات الأوضاع الجديدة الأخرى
    keep = {k: d for k, d in extras.items() if k not in todo}
    known = [t for d in (wake, cancel, *keep.values()) if d is not None for t in d.templates]
    mic = mic_name(listener.source)
    fresh = {}
    for kind, group in samples.items():
        rivals = known + [s for other, g in samples.items() if other != kind for s in g]
        fresh[kind] = TemplateDetector.from_enrollment(group, rivals, word=todo[kind], mic=mic)
    merged = {**keep, **fresh}
    save_detectors(wake, cancel, extras=merged)
    listener.command_detectors = merged  # يعمل فوراً دون إعادة تشغيل البرنامج
    print(f"\n✅ تم حفظ البصمة في {WAKE_TEMPLATE_FILE}")
    print("   (الكلمات الجديدة فقط؛ باقي بصمتك كما هي)")
    for kind, det in fresh.items():
        _describe(det, f"وضع «{todo[kind]}»")
    return merged


# ───────────────────────── صوت التنبيه ─────────────────────────
# ثلاث صفارات يميّزها الأذن دون نظر:
#   start: صفارة «ابدأ الكلام الآن» (هي نفسها عند التسجيل وبعد كلمة التنبيه وفي فحص المايك)
#   high : صفارتان قصيرتان حادتان = المستوى أعلى من الحد (ضوضاء أو صوت عالٍ/مقصوص)
#   low  : صفارة واحدة طويلة غليظة = المستوى أقل من الحد (صوت ضعيف)
#   ok   : نغمتان صاعدتان = تمام (نهاية فحص مايك ناجح)
#   ready: ثلاث نغمات صاعدة (دو-مي-صول) = اشتغل البرنامج وجاهز للاستماع (صوت البدء المعتاد في البرامج)
#   cancel: ثلاث نغمات هابطة من الأعلى للأقل (صول-مي-دو) = أُلغي التسجيل قبل أن يذهب إلى Whisper
#   off   : نغمتان هابطتان (صول ← دو، أول نغمة وآخر نغمة من «cancel») = تم إيقاف شرح الأمر بالصوت  («ok» = تشغيله)
#   up   : نغمتان صاعدتان سريعتان = تم رفع مستوى المايك (كلمة up)   |   down: نغمتان هابطتان سريعتان = تم خفضه (كلمة down)
#   mode : صفارتان متطابقتان بنفس نغمة «ساوند» (880 هرتز) وبنفس جهارتها = تم تفعيل وضع حساسية المايك
BEEP_HIGH_HZ = 1568
BEEP_LOW_HZ = 392
_BEEPS = {  # كل صفارة: قائمة (تردد، مدة بالثواني)
    "start": [(880, 0.18)],
    "high": [(BEEP_HIGH_HZ, 0.09), (BEEP_HIGH_HZ, 0.09)],
    "low": [(BEEP_LOW_HZ, 0.45)],
    "ok": [(784, 0.09), (1047, 0.14)],  # نغمتان صاعدتان = «تمام» (نهاية فحص المايك الناجح)
    "ready": [(523, 0.10), (659, 0.10), (784, 0.22)],  # دو ← مي ← صول (صاعدة): البرنامج اشتغل
    "cancel": [(784, 0.10), (659, 0.10), (523, 0.22)],  # صول ← مي ← دو (هابطة): أُلغي التسجيل
    "off": [(784, 0.10), (523, 0.22)],  # صول ← دو (هابطة): تم إيقاف شرح الأمر بالصوت
    "up": [(659, 0.07), (988, 0.10)],      # مي ← سي (صاعدة سريعة): المايك اترفع
    "down": [(988, 0.07), (659, 0.10)],    # سي ← مي (هابطة سريعة): المايك اتخفض
    "mode": [(880, 0.14), (880, 0.14)],  # صفارتان بنغمة «ساوند» نفسها (880) وبجهارتها (BEEP_AMPLITUDE): تم تفعيل وضع المايك
}
_beep_paths = {}


# جهارة الصفارات: كل الصفارات تُضبط لتبدو بنفس جهارة صفارة «ساوند» (880 هرتز بسعة 0.3). الأذن تسمع 1568 هرتز أعلى من
# 392 هرتز بنفس السعة، فنعدّل سعة كل نغمة بوزن A (A-weighting) المعتاد لقياس الجهارة.
BEEP_AMPLITUDE = 0.30  # سعة صفارة «ساوند» (المرجع). ارفعه أو اخفضه لتغيير جهارة كل الصفارات معاً
BEEP_REF_HZ = 880


def _a_weight(freq: float) -> float:
    """الكسب الخطي لوزن A عند التردد (IEC 61672): 1.0 عند 1000 هرتز."""
    f2 = float(freq) ** 2
    ra = (12194.0 ** 2 * f2 ** 2) / ((f2 + 20.6 ** 2) * np.sqrt((f2 + 107.7 ** 2) * (f2 + 737.9 ** 2)) * (f2 + 12194.0 ** 2))
    return float(ra / 0.7943)


def _beep_amplitude(freq: float) -> float:
    """سعة النغمة لتبدو بجهارة صفارة «ساوند» (ولا تتجاوز 0.9 حتى لا تتشوّه)."""
    return min(BEEP_AMPLITUDE * _a_weight(BEEP_REF_HZ) / _a_weight(freq), 0.9)


def _make_beep_file(kind: str = "start") -> str:
    rate = 44100
    chunks = []
    notes = _BEEPS[kind]
    for index, (freq, duration) in enumerate(notes):
        t = np.arange(int(duration * rate)) / rate
        chunks.append(_beep_amplitude(freq) * np.sin(2 * np.pi * freq * t) * np.hanning(len(t)))
        if index < len(notes) - 1:
            chunks.append(np.zeros(int(0.07 * rate)))  # فاصل قصير بين النغمتين
    tone = np.concatenate(chunks)
    fd, path = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes((tone * 32767).astype(np.int16).tobytes())
    atexit.register(lambda: os.path.exists(path) and os.remove(path))
    return path


def beep(kind: str = "start", wait: bool = True) -> None:
    """صفارة قصيرة: \"start\" بعد سماع كلمة التنبيه (ليعرف المستخدم أن التسجيل بدأ)، \"high\"/\"low\" عند خروج المستوى عن الحدود.
    wait=False: لا ينتظر انتهاءها (لعدّاد المستوى الحيّ). يفشل بصمت إن لم يتوفر مشغّل صوت."""
    if not WAKE_BEEP:
        return
    robot_signal.send_beep(kind)  # في الواجهة: ديف يتحرك كأنه هو اللي بيصفّر
    sound_clock.mark(sum(d for _, d in _BEEPS.get(kind, ())) + 0.1)  # المستمع يتجاهل صدى الصفارة
    try:
        if kind not in _beep_paths:
            _beep_paths[kind] = _make_beep_file(kind)
        path = _beep_paths[kind]
        players = [p for p in (shutil.which("aplay"), shutil.which("paplay")) if p]

        def _args(player):
            return [player, "-q", path] if os.path.basename(player) == "aplay" else [player, path]

        if not players:
            print("\a", end="", flush=True)
        elif wait:
            # لو المشغّل الأول فشل (aplay تحت systemd بدون جهاز افتراضي مثلاً) نجرّب التاني بدل ما الصفارة تضيع بصمت
            for player in players:
                done = subprocess.run(_args(player), timeout=3, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if done.returncode == 0:
                    break
            else:
                print("\a", end="", flush=True)
        else:
            subprocess.Popen(_args(players[0]), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        print("\a", end="", flush=True)
    if wait:
        sound_clock.mark(0.0)
        time.sleep(0.15)  # نترك الصدى يخفت قبل أن يبدأ التسجيل
