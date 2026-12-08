import contextlib
import json
import os
import re
import subprocess
import sys
import time
import wave
from collections import deque

import numpy as np
import speech_recognition as sr
import audio_utils
import mic_control
from faster_whisper import WhisperModel

# ───────────────────────── الإعدادات ─────────────────────────
# رقم المايك. None = الجهاز الافتراضي (يمكنك تجربة 12 إذا أردت المايك التناظري المباشر)
MIC_INDEX = 12

# حجم نموذج Whisper: small (سريع) | medium | large-v3-turbo (أسرع بكثير) | large-v3 (= «large»، الأدق؛ أول مرة بينزّل ~3GB ويحتاج إنترنت)
# على المعالج بدون كرت شاشة يكون large-v3 أبطأ بوضوح من large-v3-turbo؛ للرجوع للأسرع اكتب "large-v3-turbo" هنا
MODEL_SIZE = "large-v3"

# لو نسخة faster-whisper عندك قديمة ومش بتعرف الاسم ده، نحمّل نفس الموديل من Hugging Face مباشرة
MODEL_FALLBACK = "Systran/faster-whisper-large-v3"

# عدد خيوط المعالج (0 = تلقائي)
CPU_THREADS = 10

# مدة التسجيل الثابتة بالثواني: 4 ثوانٍ كافية للأمر الصوتي
RECORD_SECONDS = 8

# تقليل نسبة الكلام للضوضاء لمنع رفض الصوت
MIN_SPEECH_RATIO = 1.3

# نص توجيه Whisper لأسلوب الأوامر
INITIAL_PROMPT = "مساعد صوتي لتنفيذ أوامر لينكس بالعامية المصرية ومصطلحات البرمجة: ملف، فولدر، بايثون، مسار، تيرمنال، كود، باش، run, python, bash, git, terminal."

# رفع نسبة التسامح مع القص اللحظي للعينات
CLIP_SKIP_RATIO = 0.05

ENHANCE = True         # تحسين الصوت قبل إرساله إلى Whisper
HIGHPASS_HZ = 100      # قص الترددات المنخفضة جداً (اهتزاز، مروحة)
DENOISE = True         # تقليل الضوضاء الثابتة
# إزالة الضوضاء تُطبَّق فقط حين تلزم: Whisper مدرَّب على صوت ضوضائي، ودراسات 2025/2026 وجدت أن مرشحات التحسين
# قد ترفع نسبة الخطأ، ويزداد الضرر مع كِبر النموذج (وأنت على large-v3). وعلى إشارات صناعية قسناها: المرشح القديم
# (alpha 1.5, floor 0.15) يشوّه الكلام النظيف (SI-SNR ينزل 30←27.8 dB)، واللطيف يكاد لا يضرّه ويفيد أكثر عند 15-20 dB.
DENOISE_BELOW_RATIO = 20.0   # «نسبة الكلام» (قمة الكلام ÷ ضوضاء الغرفة) ≥ هذا الرقم ≈ غرفة هادئة (> 20 dB): بدون إزالة ضوضاء. 0 = لا تُطبَّق أبداً
DENOISE_ALPHA = 1.0          # قوة الطرح (القديم 1.5)
DENOISE_FLOOR = 0.30         # أقل كسب يُسمح به للترددات المطروحة (القديم 0.15): يترك أثراً طبيعياً بدل «صفر» مصطنع
CLARITY_DB = 4         # زيادة وضوح نطق الحروف
TARGET_RMS = 0.08      # المستوى المستهدف
DEBUG_SAVE_WAV = True  # لحفظ ملفات الصوت والتأكد منها

WHISPER_RATE = 16000   # التردد المستهدف لنموذج Whisper

# ───── فحص مستوى المايك (--level أو كلمة «حساسية» الصوتية) ─────
LEVEL_NOISE_SECONDS = 4.0    # مدة قياس ضوضاء الغرفة بالصمت (كانت ثانيتين تقريباً؛ جرّب 3 إلى 4)
LEVEL_SPEECH_SECONDS = 9.0   # مدة الكلام بعد قياس الضوضاء
LEVEL_SKIP_SECONDS = 1.5     # نتجاهل أول ثانية ونصف: فتح المايك يعمل قفزة صوت تتلاشى (كانت تُحسب ضوضاء وتطلق صفارة كاذبة)

# الصفارات (نفس صوت التسجيل): «حادة مزدوجة» لما المستوى يعلى فوق الحد، و«غليظة طويلة» لما ينزل تحته
LEVEL_BEEPS = True
LEVEL_NOISE_MAX = 0.10       # ضوضاء الغرفة أعلى من هذا الرقم ← صفارة عالية
LEVEL_NOISE_PERCENTILE = 75  # «ضوضاء الغرفة» = هذه النسبة من لحظات الصمت (75 = أعلى 25% من اللحظات لا تُحسب): نقرة أو قفزة عابرة لا ترفع الرقم، أما ضوضاء مستمرة (مروحة) فترفعه
LEVEL_NOISE_RUN_TICKS = 3    # صفارة «ضوضاء عالية» لا تُطلق إلا بعد هذا العدد من اللحظات المتتالية فوق الحد (3 = ثلاثة أرباع الثانية)، فنقرة أو قفزة لحظية لا تُفسد الفحص
LEVEL_NOISE_CLIP = 0.90      # ضوضاء الغرفة نفسها (وأنت صامت) فوق هذا الرقم = مقصوصة (مكان صاخب جداً أو حساسية عالية) ← نخفض المستوى
LEVEL_VOICE_LOW = 0.20       # قمة صوتك أقل من هذا الرقم ← صفارة منخفضة
LEVEL_VOICE_HIGH = 0.90      # قمة صوتك أعلى من هذا الرقم (أو قص) ← صفارة عالية
LEVEL_SPEECH_GRACE = 2.0     # بعد «تكلم الآن» نمهلك هذه المدة قبل صفارة «الصوت منخفض»
LEVEL_BEEP_COOLDOWN = 2.0    # أقل فاصل بين صفارتين
LEVEL_BEEP_TAIL_TICKS = 2    # وبعد التفريغ نتجاهل أيضاً هذا العدد من اللحظات (ربع ثانية لكل لحظة) أماناً من الصدى
LEVEL_START_ECHO = 0.9       # بعد صفارة «ابدأ الكلام» نرمي هذه المدة؛ مع نوم الصفارة (0.15) ولحظتي الأمان فلا يُقاس أول ≈ 1.5 ثانية
BEEP_CAL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "beep_calibration.json")  # ناتج --beep-leak
LEVEL_BEEP_ECHO = 0.6        # بعد كل صفارة نرمي هذه المدة من صوت المايك (صدى السماعة) حتى لا يُحسب ضوضاء أو قصاً
# بعد صفارة «ابدأ الكلام»: ديف يكتب هذه الكلمة في فقاعته (الواجهة) وينطقها بصوته (لو مفتاح «صوت ديف» شغّال).
# الكتابة والنطق يحصلان قبل ما نبدأ نقيس، وبعد ما يخلّص نطقها نفرّغ صوت المايك فلا يدخل صوت ديف في القياس.
LEVEL_START_WORD = "ابدأ كلام"                      # "" = بدون كتابة ولا نطق
LEVEL_START_HINT = "عُدّ من 1 إلى 5 بصوتك المعتاد"   # السطر الصغير تحت الكلمة في الفقاعة
LEVEL_SAY_ECHO = 0.6         # بعد ما ديف يخلّص النطق نرمي هذه المدة من صوت المايك (صدى السماعة والغرفة)؛ ولو قِست --beep-leak نستعمل الأكبر

# ضبط مستوى إدخال المايك تلقائياً بعد الفحص (wpctl): يختار البرنامج المستوى بنفسه من قياسك الفعلي، ولا يخرج أبداً
# عن [LEVEL_VOL_MIN, LEVEL_VOL_MAX]. عطّله بـ False أو بالخيار  --no-adjust
# القمم المطلوبة مبنية على توصيات التسجيل للكلام: قمم الكلام بين -12 و -6 dBFS (= 0.25 إلى 0.50) دون أي قص،
# وجوجل تذكر -20 إلى -10 dBFS (= 0.10 إلى 0.32) لخدمات التعرف على الكلام.
LEVEL_AUTO_ADJUST = True
LEVEL_VOL_MIN = 0.20         # أقل مستوى إدخال يضبطه البرنامج (0.20 = 20%)
LEVEL_VOL_MAX = 0.50         # أعلى مستوى إدخال يضبطه البرنامج (غيّرهما إن غيّرت المايك)
LEVEL_PEAK_MIN = 0.25        # «قمة صوتك المعتادة» أقل من هذا (-12 dBFS) = صوت منخفض
LEVEL_MIN_MOMENTS = 6         # «المعتادة» = قمة وصلتها في 6 لحظات على الأقل (ربع ثانية لكل لحظة = ثانية ونصف)
LEVEL_TARGET_TYPICAL = 0.35  # عند الرفع: نستهدف هذه القمة المعتادة (-9 dBFS)
LEVEL_TARGET_TOP = 0.55      # عند الخفض بعد قص: نستهدف ألا تتجاوز أعلى قمة هذا الرقم
LEVEL_STEP_MAX = 1.35        # أقصى تغيير في الخطوة الواحدة (×1.35 أو ÷1.35)، فيصل للمستوى على فحص أو اثنين


# ───────────────────── معالجة الصوت ─────────────────────
def resample(x, rate_in, rate_out=WHISPER_RATE):
    """تحويل معدل العينات بمرشح Kaiser-sinc (audio_utils.py): دقيق حتى أول عينة وآخر عينة من المقطع."""
    return audio_utils.resample(x, rate_in, rate_out)


def eq(x, hp_hz=0.0, shelf_db=0.0, shelf_hz=2500.0, rate=WHISPER_RATE):
    """فلتر لقص الترددات المنخفضة أو رفع الترددات العالية."""
    freqs = np.fft.rfftfreq(len(x), 1.0 / rate)
    freqs[0] = 1e-6
    resp = np.ones_like(freqs)
    if hp_hz:
        resp *= 1.0 / np.sqrt(1.0 + (hp_hz / freqs) ** 8)
    if shelf_db:
        g = 10 ** (shelf_db / 20.0)
        resp *= 1.0 + (g - 1.0) / (1.0 + (shelf_hz / freqs) ** 4)
    return np.fft.irfft(np.fft.rfft(x) * resp, n=len(x)).astype(np.float32)


def _smooth(g):
    g = np.pad(g, ((1, 1), (0, 0)), mode="edge")
    g = (g[:-2] + g[1:-1] + g[2:]) / 3.0
    g = np.pad(g, ((0, 0), (1, 1)), mode="edge")
    return (g[:, :-2] + g[:, 1:-1] + g[:, 2:]) / 3.0


def denoise(x, n_fft=512, hop=128, alpha=1.5, floor=0.15, quiet_fraction=0.15):
    """تقليل الضوضاء الثابتة بالطرح الطيفي."""
    n = len(x)
    if n < n_fft * 4:
        return x
    win = np.hanning(n_fft + 1)[:-1]
    xp = np.pad(x, (n_fft, n_fft), mode="reflect")
    n_frames = 1 + (len(xp) - n_fft) // hop
    idx = np.arange(n_fft)[None, :] + hop * np.arange(n_frames)[:, None]
    spec = np.fft.rfft(xp[idx] * win, axis=1)
    mag = np.abs(spec)

    energy = (mag ** 2).sum(axis=1)
    k = max(5, int(n_frames * quiet_fraction))
    noise = mag[np.argsort(energy)[:k]].mean(axis=0)

    gain = np.maximum(1.0 - alpha * noise / (mag + 1e-10), floor)
    gain = _smooth(gain)

    frames = np.fft.irfft(spec * gain, n=n_fft, axis=1) * win
    w2 = win ** 2
    out = np.zeros(len(xp))
    norm = np.zeros(len(xp))
    for i in range(n_frames):
        s = i * hop
        out[s:s + n_fft] += frames[i]
        norm[s:s + n_fft] += w2
    out /= np.maximum(norm, 1e-8)
    return out[n_fft:n_fft + n].astype(np.float32)


def normalize(x, target_rms=TARGET_RMS, max_gain=30.0):
    """ضبط مستوى الصوت التلقائي."""
    frame = WHISPER_RATE // 50
    n = len(x) // frame
    if n == 0:
        return x
    rms = np.sqrt((x[:n * frame].reshape(n, frame) ** 2).mean(axis=1))
    loud = np.sort(rms)[-max(1, int(n * 0.3)):]
    speech_rms = float(np.sqrt((loud ** 2).mean()))
    if speech_rms < 1e-6:
        return x
    y = x * min(target_rms / speech_rms, max_gain)
    a = np.abs(y)
    over = a > 0.7
    y[over] = np.sign(y[over]) * (0.7 + 0.3 * np.tanh((a[over] - 0.7) / 0.3))
    return y.astype(np.float32)


def speech_ratio(x, rate=WHISPER_RATE):
    """حساب نسبة الكلام إلى مستوى الضوضاء."""
    x = eq(x - float(np.mean(x)), hp_hz=HIGHPASS_HZ, rate=rate)
    frame = rate // 50
    n = len(x) // frame
    if n < 10:
        return 0.0
    rms = np.sqrt((x[:n * frame].reshape(n, frame) ** 2).mean(axis=1))
    noise = float(np.percentile(rms, 10))
    speech = float(np.percentile(rms, 95))
    return speech / max(noise, 1e-5)


def wants_denoise(ratio):
    """هل نزيل الضوضاء؟ فقط لو الغرفة ضوضائية (نسبة الكلام أقل من DENOISE_BELOW_RATIO)."""
    return bool(DENOISE and DENOISE_BELOW_RATIO > 0 and (ratio is None or ratio < DENOISE_BELOW_RATIO))


def enhance(x, ratio=None, denoise_on=None, clarity_db=None, alpha=None, floor=None):
    """تحسين الصوت قبل Whisper. الوسائط الاختيارية لاختبار المقارنة  --ab  فقط؛ بدونها تُستعمل إعدادات الملف."""
    x = x - float(np.mean(x))
    x = eq(x, hp_hz=HIGHPASS_HZ)
    if wants_denoise(ratio) if denoise_on is None else denoise_on:
        x = denoise(x, alpha=DENOISE_ALPHA if alpha is None else alpha, floor=DENOISE_FLOOR if floor is None else floor)
    shelf = CLARITY_DB if clarity_db is None else clarity_db
    if shelf:
        x = eq(x, shelf_db=shelf)
    return normalize(x)


def save_wav(path, samples, rate=WHISPER_RATE):
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())


# ───────────────────── التسجيل والتفريغ ─────────────────────
LEVEL_MODE = __name__ == "__main__" and ("--level" in sys.argv or "--beep-leak" in sys.argv)

if LEVEL_MODE:
    whisper_model = None
else:
    print(f"⏳ جاري تحميل نموذج Whisper ({MODEL_SIZE})...")
    try:
        whisper_model = WhisperModel(MODEL_SIZE, device="cpu", compute_type="int8", cpu_threads=CPU_THREADS)
    except ValueError:  # الاسم غير معروف في نسخة faster-whisper القديمة (الأفضل: pip install -U faster-whisper)
        print(f"⚠️ faster-whisper عندك مش بيعرف «{MODEL_SIZE}»، هحمّله من {MODEL_FALLBACK}")
        whisper_model = WhisperModel(MODEL_FALLBACK, device="cpu", compute_type="int8", cpu_threads=CPU_THREADS)
    print("✅ تم تحميل النموذج بنجاح!")

recognizer = sr.Recognizer()


def _decode(audio_array, use_vad=True):
    segments, _ = whisper_model.transcribe(
        audio_array,
        language="ar",
        beam_size=5,
        temperature=0.0,
        vad_filter=use_vad,
        condition_on_previous_text=False,
        initial_prompt=INITIAL_PROMPT or None,
    )
    return list(segments)


def run_whisper(audio_array, use_vad=True):
    return "".join(segment.text for segment in _decode(audio_array, use_vad)).strip()


def is_prompt_echo(text):
    t = text.strip(" .،,؟?!…")
    return bool(INITIAL_PROMPT and t and t in INITIAL_PROMPT)


@contextlib.contextmanager
def open_mic():
    """يفتح المايك بالرقم MIC_INDEX. لو الرقم اتغيّر أو الجهاز مشغول (اجتماع Teams، سماعة اتوصلت، ...) يجرّب المايك الافتراضي
    بدل ما يفشل: الفحص من زرار الواجهة بيفتح مايك لوحده، وكان بيتعطل لو الرقم 12 اتغيّر."""
    import wake_word  # بنفس طريقة main.py في فتح المايك (فيه الرجوع للافتراضي والرسالة)
    mic = wake_word.open_microphone(MIC_INDEX)
    try:
        opened = mic.__enter__()
    except (OSError, AssertionError) as error:
        if MIC_INDEX is None:
            raise
        wake_word._warn_mic_fallback(MIC_INDEX, error)
        mic = sr.Microphone()
        opened = mic.__enter__()
    try:
        yield opened
    finally:
        mic.__exit__(None, None, None)


def mic_name(source):
    try:
        pa = source.audio
        if source.device_index is not None:
            info = pa.get_device_info_by_index(source.device_index)
        else:
            info = pa.get_default_input_device_info()
        return f"{info['name']} @ {int(info['defaultSampleRate'])} Hz"
    except Exception:
        return "غير معروف"


def source_volume():
    """(مستوى إدخال المايك 0..1 أو None، مكتوم؟): من wpctl وإن لم يعمل فمن pactl."""
    volume, muted, _ = mic_control.get_volume()
    return volume, muted


def voice_levels(noise_peaks, speech_peaks):
    """يرجع (ضوضاء الغرفة، قمة صوتك المعتادة). المعتادة = القمة التي وصلتها في LEVEL_MIN_MOMENTS لحظات على الأقل
    (كل لحظة ربع ثانية)، أي أن مجرد قمتين أو ثلاث عابرة لا تكفي لنعتبر صوتك مرتفعاً."""
    floor = float(np.percentile(noise_peaks, LEVEL_NOISE_PERCENTILE)) if noise_peaks else 0.0
    ranked = sorted(speech_peaks, reverse=True)
    typical = float(ranked[min(LEVEL_MIN_MOMENTS, len(ranked)) - 1]) if ranked else 0.0
    return floor, typical


def level_report(noise_peaks, speech_peaks, clipped):
    """يطبع التقرير ويرجع الحكم: muted | noisy | nosignal | clipped | low | good (أو None إن لم يُرصد كلام)."""
    if not speech_peaks:
        return None
    top = max(speech_peaks)
    floor, typical = voice_levels(noise_peaks, speech_peaks)
    vol, muted = source_volume()
    vol_txt = f" | مستوى الإدخال الحالي: {vol * 100:.0f}%" if vol is not None else ""
    print(f"\n📊 ضوضاء الغرفة: {floor:.2f} | أعلى قمة للكلام: {top:.2f} | قمة صوتك المعتادة: {typical:.2f}{vol_txt}")
    if muted:
        print("🔇 المايك مكتوم (MUTED): ألغِ الكتم من إعدادات الصوت.")
        return "muted"
    if floor >= LEVEL_NOISE_MAX:
        print(f"⚠️ الضوضاء المحيطة عالية (الحد {LEVEL_NOISE_MAX:.2f}): ابعد عن المروحة أو الأصوات الخلفية.")
    if floor >= LEVEL_NOISE_CLIP:  # قبل فحص «لا صوت كافٍ»: الضوضاء نفسها مقصوصة فلا يمكن الحكم على صوتك أصلاً
        print(f"🔴 الضوضاء المحيطة نفسها مقصوصة ({floor:.2f}): المكان صاخب جداً أو حساسية المايك عالية.")
        return "noisy"
    if top < max(0.03, 2 * floor):
        print("⚠️ لم يتم رصد صوت كافٍ أعلى من الضوضاء.")
        return "nosignal"
    if clipped or top > 0.95:
        print("🔴 الصوت عالٍ جداً ومقصوص: ابعد عن المايك.")
        return "clipped"
    if typical < LEVEL_PEAK_MIN:
        print("⚠️ الصوت منخفض: قرّب من المايك وتكلم بصوت أوضح.")
        return "low"
    print("✅ المستوى مناسب وممتاز للتشغيل!")
    return "good"


def _level_beep(kind, wait=False):
    """صفارة من wake_word.py (نفس صوت التسجيل). لا ينتظر انتهاءها إلا إن طُلب (wait)."""
    if not LEVEL_BEEPS or "--no-beeps" in sys.argv:  # --no-beeps: لمقارنة القياس بدون أي صفارة
        return
    try:
        from wake_word import beep
        beep(kind, wait=wait)
    except Exception:
        print("\a", end="", flush=True)


def _level_say(word, hint=""):
    """بعد صفارة «ابدأ الكلام»: ديف يكتب الكلمة في فقاعته (في الواجهة فقط) وينطقها بصوته لو «صوت ديف» شغّال.
    speak.say لا يرجع إلا بعد ما الصوت يخلص، والمستدعي يفرّغ صوت المايك بعده فلا يدخل صوت ديف في القياس.
    يرجع True لو نطقها فعلاً. لا يوقف الفحص أبداً عند أي مشكلة في الصوت."""
    if not word:
        return False
    try:
        import robot_signal
        robot_signal.send("listening", word, hint)  # خارج الواجهة لا يطبع شيئاً
    except Exception:
        pass
    try:
        import speak
        if not speak.is_enabled():  # مفتاح «صوت ديف»: الكلمة المكتوبة تفضل، والنطق يتوقف
            return False
        print(f"🔊 {word}", flush=True)
        if speak.say(word):
            return True
        print("(لا يوجد محرك صوت: شغّل ./setup_voice.sh أو ثبّت espeak-ng)")
    except Exception as error:
        print(f"(تعذّر النطق: {error})")
    return False


def auto_adjust_volume(verdict, top, typical, clipped=False, floor=0.0):
    """يختار مستوى إدخال المايك بنفسه من القياس ويضبطه (wpctl أو pactl) داخل [LEVEL_VOL_MIN, LEVEL_VOL_MAX] فقط.
    clipped/noisy: يخفض لتصبح أعلى قمة ≈ LEVEL_TARGET_TOP | low: يرفع لتصبح قمتك المعتادة ≈ LEVEL_TARGET_TYPICAL
    nosignal (لا صوت واضح والغرفة هادية): يرفع خطوة واحدة، فمايك منخفض جداً بالذات يحتاج رفعاً.
    حجم الصوت يتبع المستوى تقريباً بالقوة الثالثة (مقياس إدراكي، وهذا ما تُظهره قياساتنا)، فنأخذ الجذر التكعيبي،
    ونحدّ الخطوة بـ LEVEL_STEP_MAX كي لا نتجاوز الهدف؛ أعد الفحص ليقترب أكثر.
    كل نتيجة (ضبط أو عدم ضبط) تُطبع بسببها، فلا يسكت أبداً. يرجع المستوى الجديد أو None إن لم يغيّر شيئاً."""
    if verdict == "good":
        print("ℹ️ مفيش ضبط تلقائي: المستوى مناسب أصلاً.")
        return None
    if verdict not in ("clipped", "noisy", "low", "nosignal"):
        return None  # muted: التقرير قال السبب
    if verdict == "nosignal" and floor >= LEVEL_NOISE_MAX:
        print("ℹ️ مفيش ضبط تلقائي: ما سمعتش صوتك والغرفة صاخبة، ورفع المايك هيزوّد الضوضاء. قلّل الضوضاء وأعد الفحص.")
        return None
    vol, muted, tool = mic_control.get_volume()
    if vol is None:
        print(f"⚠️ مفيش ضبط تلقائي: ما قدرتش أقرأ مستوى المايك ({tool}). {mic_control.hint()}")
        return None
    if muted:
        print("ℹ️ مفيش ضبط تلقائي: المايك مكتوم (MUTED).")
        return None
    kind = "low" if verdict == "nosignal" else verdict
    if kind in ("clipped", "noisy"):
        # noisy: الضوضاء نفسها مقصوصة، فقيمتها الحقيقية أعلى من 1 أيضاً
        top_estimate = max(top, 1.3) if (clipped or kind == "noisy") else top  # القمة المقصوصة قيمتها الحقيقية أعلى من 1
        gain = LEVEL_TARGET_TOP / top_estimate
    else:
        gain = LEVEL_TARGET_TYPICAL / max(typical, 0.05)
    factor = min(max(gain ** (1 / 3), 1 / LEVEL_STEP_MAX), LEVEL_STEP_MAX)
    new = min(max(vol * factor, LEVEL_VOL_MIN), LEVEL_VOL_MAX)
    limits = f"{LEVEL_VOL_MIN * 100:.0f}%–{LEVEL_VOL_MAX * 100:.0f}%"
    if abs(new - vol) < 0.01:
        edge = "الأعلى" if kind == "low" else "الأدنى"
        if (kind == "low" and vol >= LEVEL_VOL_MAX - 0.005) or (kind in ("clipped", "noisy") and vol <= LEVEL_VOL_MIN + 0.005):
            advice = ("قرّب من المايك" if kind == "low" else
                      "المكان صاخب جداً: استعمل مايك سماعة قريباً من فمك" if kind == "noisy" else "ابعد عن المايك")
            print(f"ℹ️ المايك عند الحد {edge} المسموح ({vol * 100:.0f}%، المسموح {limits}): {advice} أو غيّر LEVEL_VOL_MIN/MAX.")
        else:
            print(f"ℹ️ مفيش ضبط تلقائي: التغيير المطلوب أقل من 1% (المايك على {vol * 100:.0f}%).")
        return None
    ok, detail = mic_control.set_volume(new)
    if not ok:
        print(f"⚠️ ما قدرتش أضبط مستوى المايك: {detail}")
        return None
    after, _ = source_volume()
    shown = (after if after is not None else new) * 100
    print(f"🔧 ضبطت مستوى المايك من {vol * 100:.0f}% إلى {shown:.0f}% (المسموح {limits}، بـ{detail}). أعد الفحص للتأكد.")
    if verdict == "nosignal":
        print("   (ما سمعتش صوت واضح فرفعت المايك خطوة. لو ما كنتش بتتكلم تجاهل الخطوة دي وأعد الفحص.)")
    return new


def saved_echo():
    """مدة التفريغ التي قاسها  python final_code.py --beep-leak  على جهازك (0 إن لم تُشغَّل بعد)."""
    try:
        with open(BEEP_CAL_FILE, encoding="utf-8") as f:
            return float(json.load(f).get("drain_seconds", 0.0))
    except (OSError, ValueError, TypeError):
        return 0.0


def _drain_mic(source, seconds):
    """يرمي صوت المايك المتراكم ثم `seconds` ثانية جديدة (صدى الصفارة من السماعة) دون حسابها في القياس."""
    def flush():
        try:
            stream = source.stream.pyaudio_stream
            available = stream.get_read_available()
            if available > 0:
                stream.read(available, exception_on_overflow=False)
        except Exception:
            pass
    flush()
    for _ in range(max(1, int(seconds * source.SAMPLE_RATE / source.CHUNK))):
        source.stream.read(source.CHUNK)
    flush()


def level_meter(seconds=None, source=None):
    """عدّاد حيّ لقياس مستوى الصوت بعد تجاهل قفزة فتح المايك.
    seconds: المدة الكلية (الافتراضي: تجاهل + LEVEL_NOISE_SECONDS + LEVEL_SPEECH_SECONDS).
    source: مايك مفتوح أصلاً (من كلمة «حساسية» في main.py)؛ بدونه نفتح المايك بأنفسنا."""
    total = seconds or (LEVEL_SKIP_SECONDS + LEVEL_NOISE_SECONDS + LEVEL_SPEECH_SECONDS)
    if source is not None:
        return _level_meter_on(source, total)
    with open_mic() as opened:
        return _level_meter_on(opened, total)


def _level_meter_on(source, seconds):
    tick_seconds = 0.25
    skip_ticks = int(round(LEVEL_SKIP_SECONDS / tick_seconds))
    silent_ticks = skip_ticks + int(round(LEVEL_NOISE_SECONDS / tick_seconds))  # حتى هذه اللحظة نقيس الضوضاء
    total_ticks = int(seconds / tick_seconds)
    noise_peaks, speech_peaks, clipped_any = [], [], False
    last_beep, noise_run, speech_started = -1e9, 0, 0.0
    tail_skip = 0          # لحظات تلي الصفارة مباشرة: لا تُقاس ولا تُرسم (صداها)
    noise_frozen = False   # يصير True عند صفارة «ابدأ الكلام» فقط (صفارة تحذير الضوضاء لم تعد تُجمّد القياس: كانت تُبقي القفزة وترمي باقي الصمت فيرتفع الرقم)
    spikes = []            # (الثانية منذ فتح المايك، القمة) للحظات الصمت التي تجاوزت الحد: تُطبع في النهاية لتعرف متى حصلت القفزة
    opened_at = time.time()
    beep_count = 0

    def alert(kind, now, in_noise_phase=False):
        """صفارة كاملة (ننتظر انتهاءها) ثم نرمي ما التقطه المايك أثناءها وصداها، مع فاصل زمني بين الصفارات.
        السماعة قرب المايك فتدخل الصفارة فيه وتبدو «قصاً»؛ لذلك لا نقيس أبداً أثناءها ولا بعدها بقليل."""
        nonlocal last_beep, tail_skip, noise_frozen, beep_count
        if now - last_beep < LEVEL_BEEP_COOLDOWN:
            return
        _level_beep(kind, wait=True)
        _drain_mic(source, max(LEVEL_BEEP_ECHO, saved_echo()))
        last_beep, tail_skip, beep_count = time.time(), LEVEL_BEEP_TAIL_TICKS, beep_count + 1

    print(f"🎤 المايك المستخدم: {mic_name(source)}")
    print(f"⏱️ مدة الفحص: {total_ticks * tick_seconds:g} ثانية")
    print(f"🤫 اصمت {LEVEL_NOISE_SECONDS:g} ثوانٍ لقياس ضوضاء الغرفة...")
    per_tick = max(1, int(tick_seconds * source.SAMPLE_RATE / source.CHUNK))
    recent = deque(maxlen=12)
    try:
        for tick in range(total_ticks):
            data = b"".join(source.stream.read(source.CHUNK) for _ in range(per_tick))
            if tick < skip_ticks:  # تجاهل أول نصف ثانية لحذف قفزة فتح مسار الصوت اللحظية (Spike)
                continue

            if tick == silent_ticks:
                # انتهى قياس الضوضاء: صفارة «ابدأ الكلام» (نفس صوت التسجيل في كل البرنامج)
                print("\n🗣️ تكلم الآن بصوتك المعتاد (مثلاً عُدّ من 1 إلى 5)...")
                _level_beep("start", wait=True)
                spoke = _level_say(LEVEL_START_WORD, LEVEL_START_HINT)  # بعد الصفارة: ديف يكتب «ابدأ كلام» وينطقها (ويرجع بعد ما يخلّص)
                # المايك قريب من السماعة: نرمي صوت الصفارة وصوت ديف وصداهما قبل ما نبدأ نقيس كلامك (ما يتحسبش ولا يترسم)
                _drain_mic(source, max(LEVEL_SAY_ECHO if spoke else LEVEL_START_ECHO, saved_echo()))
                speech_started, tail_skip, beep_count = time.time(), LEVEL_BEEP_TAIL_TICKS, beep_count + 1
                noise_frozen = True  # قياس الضوضاء انتهى
                continue

            if tail_skip > 0:  # صدى صفارة: لا نقيسه ولا نرسمه
                tail_skip -= 1
                continue

            now = time.time()
            x = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
            peak = float(np.abs(x).max()) if x.size else 0.0
            hit = bool((np.abs(x) >= 0.999).any())
            in_speech = tick > silent_ticks
            want = None  # الصفارة المطلوبة لهذه اللحظة (تُطلق بعد رسم العمود، فالعمود هو السبب لا النتيجة)

            recent.append((peak, hit))
            held = max(p for p, _ in recent)

            if in_speech:
                speech_peaks.append(peak)
                clipped_any = clipped_any or hit
                if hit or peak >= LEVEL_VOICE_HIGH:
                    want = "high"             # صوتك عالٍ أو مقصوص
                elif now - speech_started >= LEVEL_SPEECH_GRACE and held < LEVEL_VOICE_LOW:
                    want = "low"              # صوتك ضعيف
            else:
                if not noise_frozen:
                    noise_peaks.append(peak)
                noise_run = noise_run + 1 if peak >= LEVEL_NOISE_MAX else 0
                if peak >= LEVEL_NOISE_MAX:
                    spikes.append((now - opened_at, peak))
                if noise_run >= LEVEL_NOISE_RUN_TICKS:  # فوق الحد بشكل متواصل: ليست نقرة عابرة
                    want, noise_run = "high", 0

            if any(c for _, c in recent) and in_speech:
                status = "🔴 CLIPPING"
            elif not in_speech:  # أثناء قياس الضوضاء: الهدوء هو المطلوب
                status = "⚠️ HIGH" if held >= LEVEL_NOISE_MAX else "✅ OK"
            elif held < LEVEL_VOICE_LOW:
                status = "🔇 LOW"
            elif held <= LEVEL_VOICE_HIGH:
                status = "✅ OK"
            else:
                status = "⚠️ HIGH"

            bar = "█" * int(round(min(peak, 1.0) * 30))
            print(f"\r{peak:4.2f} {bar:<30} | 3s max {held:4.2f} {status:<15}", end="", flush=True)
            if want:
                alert(want, now, in_noise_phase=not in_speech)
    except KeyboardInterrupt:
        pass
    print()
    if spikes:
        shown = " ، ".join(f"{t:.1f}ث ({v:.2f})" for t, v in spikes[:8])
        print(f"⚡ لحظات صمت تجاوزت {LEVEL_NOISE_MAX:.2f} (الثانية منذ فتح المايك): {shown} — لو تتكرر في نفس الثانية فالسبب حدث في جهازك (مروحة، نقرة، تغيير مستوى المايك).")
    if beep_count:
        print(f"🔔 صفارات أثناء الفحص: {beep_count}. اللحظات أثناءها وبعدها مباشرة لم تدخل في القياس.")
    verdict = level_report(noise_peaks, speech_peaks, clipped_any)
    # صفارة الحكم الأخيرة (للمستخدم بلا نظر): نغمتان صاعدتان = ممتاز، حادة مزدوجة = عالٍ/مقصوص، غليظة = منخفض أو لا إشارة
    if verdict == "good":
        _level_beep("ok", wait=True)
    elif verdict in ("clipped", "noisy"):
        _level_beep("high", wait=True)
    elif verdict in ("low", "nosignal", "muted"):
        _level_beep("low", wait=True)
    if LEVEL_AUTO_ADJUST and "--no-adjust" not in sys.argv:
        if speech_peaks:
            floor, typical = voice_levels(noise_peaks, speech_peaks)
            auto_adjust_volume(verdict, max(speech_peaks), typical, clipped_any, floor)
        else:
            print("ℹ️ مفيش ضبط تلقائي: ما اتسجّلش كلام خالص في الفحص (اتأكد إن المايك مش مكتوم وإنك اتكلمت بعد صفارة «ابدأ الكلام»).")
    elif verdict in ("low", "nosignal", "clipped", "noisy"):
        print("ℹ️ الضبط التلقائي مقفول في هذا الفحص (خيار «اضبط المايك تلقائياً» غير مفعّل أو --no-adjust)، فمستوى المايك ما اتغيّرش.")


def beep_leak_test(source=None):
    """يقيس هل تدخل الصفارات المايك فعلاً، وبعد كم ثانية، وكم تدوم. اصمت تماماً أثناء الاختبار (حوالي 12 ثانية).
    يحفظ النتيجة في beep_calibration.json فيستعملها فحص المايك لتحديد مدة التفريغ بعد كل صفارة."""
    if source is None:
        with open_mic() as opened:
            return beep_leak_test(opened)
    from wake_word import beep, _BEEPS

    chunk_seconds = source.CHUNK / source.SAMPLE_RATE

    def listen(seconds):
        """يرجع [(الوقت منذ البداية، القمة)] لكل قطعة صغيرة (≈ 21 مللي ثانية)."""
        started, points = time.monotonic(), []
        while time.monotonic() - started < seconds:
            x = np.frombuffer(source.stream.read(source.CHUNK), dtype=np.int16).astype(np.float32) / 32768.0
            points.append((time.monotonic() - started, float(np.abs(x).max()) if x.size else 0.0))
        return points

    print(f"🎤 المايك المستخدم: {mic_name(source)}")
    print("🤫 اصمت تماماً حتى ينتهي الاختبار (صفارات ثلاث، كل واحدة تُقاس على حدة)...")
    _drain_mic(source, 1.0)  # لا نقيس قفزة فتح المايك
    base = [p for _, p in listen(1.5)]
    base_p95, base_max = float(np.percentile(base, 95)), max(base)
    limit = max(3 * base_p95, 1.5 * base_max, 0.03)
    print(f"📏 ضوضاء الغرفة: {base_p95:.2f} (الحد الذي نعتبره صفارة داخلة: {limit:.2f})")

    needed, worst_end, any_leak = 0.0, 0.0, False
    for kind in ("start", "high", "low"):
        beep(kind, wait=False)  # يرجع فوراً؛ فالأوقات أدناه نسبة لإصدار الصفارة (يشمل تأخير التشغيل والالتقاط)
        points = listen(2.5)
        loud = [(t, p) for t, p in points if p >= limit]
        label = {"start": "صفارة البدء", "high": "الصفارة الحادة", "low": "الصفارة الغليظة"}[kind]
        if not loud:
            print(f"   ✅ {label}: لا تدخل المايك (أعلى قمة {max(p for _, p in points):.2f}).")
        else:
            any_leak = True
            first, last, peak = loud[0][0], loud[-1][0], max(p for _, p in loud)
            worst_end = max(worst_end, last)
            returns_at = sum(d for _, d in _BEEPS[kind]) + 0.1 + 0.15  # متى يرجع beep(wait=True): تشغيل + بدء المشغّل + نوم
            needed = max(needed, last + 0.3 - returns_at)
            print(f"   ⚠️ {label}: تدخل المايك بقمة {peak:.2f}، تظهر بعد {first:.2f} ث وتنتهي بعد {last:.2f} ث من إصدارها.")
        time.sleep(0.3)
        _drain_mic(source, 0.3)

    if any_leak:
        drain = round(max(0.0, needed), 2)  # ما بقي من الصدى بعد رجوع الصفارة + هامش 0.3 ث
        with open(BEEP_CAL_FILE, "w", encoding="utf-8") as f:
            json.dump({"drain_seconds": drain, "leak_ends_after": round(worst_end, 2), "limit": round(limit, 3)}, f)
        print(f"\n🔧 سأفرّغ {drain:g} ث بعد كل صفارة في فحص المايك (محفوظ في beep_calibration.json).")
        print("   أي عمود عالٍ يظهر بعد ذلك عند «تكلم الآن» هو صوتك أنت.")
    else:
        try:
            os.remove(BEEP_CAL_FILE)
        except OSError:
            pass
        print("\n✅ الصفارات لا تدخل المايك على جهازك. أي عمود عالٍ يظهر عند «تكلم الآن» هو صوتك أنت (غالباً تبدأ بصوت أعلى من المعتاد).")


def _record(source):
    print(f"\n🎤 المايك المستخدم: {mic_name(source)}")
    print(f"🎙️ تكلم الآن ({RECORD_SECONDS} ثوانٍ): جملة مثل «افتح فايرفوكس»...")
    return recognizer.record(source, duration=RECORD_SECONDS)


def record_and_transcribe(source=None, audio=None):
    """يسجّل الأمر ويفرّغه إلى نص.
    source: مايك مفتوح أصلاً فنسجّل على نفس المجرى بدل إغلاق المايك وفتحه من جديد
            (إعادة الفتح تفشل أحياناً مع أجهزة hw وتتغيّر أرقام الأجهزة).
    audio:  تسجيل جاهز (AudioData) يلتقطه main.py في وضع كلمة التنبيه (يتوقف عند انتهاء كلامك ويدعم الإلغاء)؛
            عندها لا نسجّل شيئاً ونعالج هذا التسجيل فقط.
    بدونهما نفتح المايك بأنفسنا كما كان."""
    own_mic = audio is None and source is None
    if audio is None:
        if source is None:
            with open_mic() as own_source:
                audio = _record(own_source)
        else:
            audio = _record(source)

    print("🛑 تم التسجيل، جاري المعالجة...")

    if DEBUG_SAVE_WAV:
        with open("debug_raw.wav", "wb") as f:
            f.write(audio.get_wav_data())

    raw = np.frombuffer(audio.get_raw_data(), dtype=np.int16).astype(np.float32) / 32768.0
    
    # قص أول 0.2 ثانية لتفادي نقرة تشغيل المايك (لا حاجة لذلك إن كان المايك مفتوحاً أصلاً)
    trim_samples = int(audio.sample_rate * (0.2 if own_mic else 0.0))
    if len(raw) > trim_samples:
        raw = raw[trim_samples:]

    peak = float(np.abs(raw).max()) if raw.size else 0.0
    clipped = float(np.mean(np.abs(raw) >= 0.999)) if raw.size else 0.0
    print(f"📈 أعلى مستوى للصوت: {peak:.2f} | العينات المقصوصة: {clipped * 100:.1f}%")

    if peak < 0.01:
        print("⚠️ الصوت صامت تماماً، تأكد من أن المايك غير مكتوم.")
        return ""

    samples = resample(raw, audio.sample_rate)
    ratio = speech_ratio(samples)
    print(f"⏱️ مدة الصوت: {len(raw) / audio.sample_rate:.1f} ث | نسبة الكلام: {ratio:.1f}")

    if ratio < MIN_SPEECH_RATIO:
        print("⚠️ لم أسمع كلاماً واضحاً كافياً، حاول التحدث بصوت أوضح وأقرب.")
        return ""

    if ENHANCE and DENOISE:
        if wants_denoise(ratio):
            print(f"🧹 غرفة فيها ضوضاء (النسبة {ratio:.1f}): إزالة ضوضاء لطيفة")
        else:
            print(f"🧹 غرفة هادئة (النسبة {ratio:.1f}): بدون إزالة ضوضاء، أدق مع Whisper")
    clean = enhance(samples, ratio) if ENHANCE else samples
    if DEBUG_SAVE_WAV:
        save_wav("debug_clean.wav", clean)

    print("⚡ جاري تحويل الكلام إلى نص...")
    try:
        text = run_whisper(clean, use_vad=True)
    except Exception as e:
        print(f"⚠️ تجربة التفريغ بدون VAD ({e})...")
        text = run_whisper(clean, use_vad=False)

    if is_prompt_echo(text):
        print("⚠️ لم يتم استيعاب الكلمات بشكل كافٍ.")
        return ""
    return text


# ───────────────────── مقارنة معالجات الصوت على تسجيلاتك (--ab) ─────────────────────
# python final_code.py --ab عينة1.wav عينة2.wav ...
# لكل wav يجرّب عدة طرق معالجة ثم يفرّغها بـ Whisper ويطبع النص ومقياس الثقة. ضع بجانب كل wav ملف .txt بالنص الصحيح
# (بنفس الاسم) فيحسب نسبة الخطأ في الحروف CER لكل طريقة، ويرتّبها ويقترح الإعدادات الأفضل لك. الملف الذي يحفظه
# البرنامج عند كل أمر (debug_raw.wav) يصلح عيّنة: انسخه باسم جديد بعد كل أمر تريده في المقارنة.
_AR_MARKS = re.compile("[\u064B-\u0652\u0670\u0640]")


def normalize_ar(text):
    """توحيد الكتابة قبل المقارنة: بلا تشكيل ولا تطويل ولا علامات، وأ/إ/آ ← ا، ى ← ي، ة ← ه."""
    t = _AR_MARKS.sub("", text or "")
    t = re.sub("[أإآٱ]", "ا", t).replace("ى", "ي").replace("ة", "ه")
    return " ".join(re.sub(r"[^\w\s]", " ", t).split())


def edit_distance(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def cer(hyp, ref):
    """نسبة الخطأ في الحروف (0 = مطابق تماماً) بعد توحيد الكتابة."""
    h, r = normalize_ar(hyp), normalize_ar(ref)
    return edit_distance(h, r) / max(len(r), 1)


def read_wav(path):
    with wave.open(path, "rb") as wf:
        if wf.getsampwidth() != 2:
            raise ValueError(f"{path}: مدعوم PCM بدقة 16 بت فقط")
        channels, rate = wf.getnchannels(), wf.getframerate()
        data = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
    if channels > 1:
        data = data[::channels]
    return data.astype(np.float32) / 32768.0, rate


def ab_variants():
    """(مفتاح، وصف، دالة المعالجة، الإعداد الذي يطابقها في هذا الملف)."""
    def fresh(x, rate):
        return audio_utils.resample(x, rate, WHISPER_RATE)

    def with_ratio(build):
        def run(x, rate):
            y = fresh(x, rate)
            return build(y, speech_ratio(y))
        return run

    def legacy(x, rate):
        y = audio_utils.legacy_resample(x, rate, WHISPER_RATE)
        return enhance(y, denoise_on=True, clarity_db=4, alpha=1.5, floor=0.15)

    return [
        ("raw", "خام: تحويل المعدل فقط", fresh, "ENHANCE = False"),
        ("v8", "القديم v8: FFT + إزالة ضوضاء قوية دائماً", legacy, "DENOISE_BELOW_RATIO = 1e9 و DENOISE_ALPHA = 1.5 و DENOISE_FLOOR = 0.15 (يحاكي القديم؛ والتحويل الجديد يبقى لأنه أدق دائماً)"),
        ("auto", "الجديد التلقائي (إعدادات الملف الحالية)", with_ratio(lambda y, r: enhance(y, r)), "كما هو الآن"),
        ("nodn", "الجديد بدون إزالة ضوضاء", with_ratio(lambda y, r: enhance(y, r, denoise_on=False)), "DENOISE = False"),
        ("plain", "الجديد بلا إزالة ضوضاء وبلا رفع وضوح",
         with_ratio(lambda y, r: enhance(y, r, denoise_on=False, clarity_db=0)), "DENOISE = False و CLARITY_DB = 0"),
        ("mild", "الجديد بإزالة ضوضاء لطيفة دائماً",
         with_ratio(lambda y, r: enhance(y, r, denoise_on=True)), "DENOISE_BELOW_RATIO = 1e9"),
    ]


def ab_test(paths):
    if not paths:
        print("الاستعمال:  python final_code.py --ab عينة1.wav [عينة2.wav ...]\n"
              "ضع بجانب كل wav ملف .txt بنفس الاسم فيه النص الصحيح لتحصل على نسبة الخطأ الحقيقية.")
        return
    variants = ab_variants()
    stats = {key: {"cer": [], "lp": [], "secs": []} for key, *_ in variants}
    for path in paths:
        x, rate = read_wav(path)
        ref_path = os.path.splitext(path)[0] + ".txt"
        ref = open(ref_path, encoding="utf-8").read().strip() if os.path.exists(ref_path) else None
        print(f"\n══ {path}  ({len(x) / rate:.1f} ث @ {rate} Hz)" + (f"  | المطلوب: «{ref}»" if ref else "  | بلا ملف .txt: نعرض الثقة فقط"))
        for key, label, build, _ in variants:
            text, lp, secs = None, float("nan"), 0.0
            try:
                started = time.perf_counter()
                segments = _decode(build(x, rate))
                secs = time.perf_counter() - started
                text = "".join(seg.text for seg in segments).strip()
                if segments:
                    lp = float(np.mean([seg.avg_logprob for seg in segments]))
            except Exception as error:
                text = f"(فشل: {error})"
            error_rate = cer(text, ref) if ref is not None and text is not None else None
            stats[key]["lp"].append(lp)
            stats[key]["secs"].append(secs)
            if error_rate is not None:
                stats[key]["cer"].append(error_rate)
            shown = f"CER {error_rate * 100:5.1f}%" if error_rate is not None else "CER  —   "
            print(f"  {label:46} {shown} | ثقة {lp:6.2f} | {secs:4.1f} ث\n      «{text}»")

    def mean(values):
        values = [v for v in values if v == v]
        return float(np.mean(values)) if values else float("nan")

    have_cer = any(st["cer"] for st in stats.values())
    # عند التعادل (فرق CER أقل من 1% والثقة أقل من 0.1) نفضّل ما هو مستعمل الآن ثم الأبسط: لا نوصي بتغيير بسبب صدفة
    prefer = ["auto", "nodn", "plain", "mild", "raw", "v8"]
    order = sorted(variants, key=lambda v: (round(mean(stats[v[0]]["cer"]), 2) if have_cer else 0.0,
                                            round(-mean(stats[v[0]]["lp"]), 1), prefer.index(v[0])))
    print("\n" + "=" * 60 + f"\nالملخص على {len(paths)} عيّنة (الأفضل أولاً" + (": حسب CER ثم الثقة)" if have_cer else ": حسب الثقة فقط)"))
    for key, label, _, _ in order:
        st = stats[key]
        cer_txt = f"CER {mean(st['cer']) * 100:5.1f}%" if st["cer"] else "CER  —   "
        print(f"  {label:46} {cer_txt} | ثقة {mean(st['lp']):6.2f} | {mean(st['secs']):4.1f} ث")
    best = order[0]
    print(f"\nالأفضل على تسجيلاتك: {best[1]}\n  الإعداد في final_code.py: {best[3]}")
    if not have_cer:
        print("تنبيه: الثقة (avg_logprob) ليست دقة فعلية. أضف ملفات .txt بالنص الصحيح للمقارنة الحقيقية.")
    if len(paths) < 8:
        print(f"تنبيه: {len(paths)} عيّنة قليلة؛ فروق صغيرة بين الطرق قد تكون صدفة. الأفضل 10 عيّنات فأكثر بأصوات وأماكن مختلفة.")


if __name__ == "__main__":
    if "--ab" in sys.argv:
        ab_test([a for a in sys.argv[sys.argv.index("--ab") + 1:] if not a.startswith("--")])
    elif "--beep-leak" in sys.argv:
        beep_leak_test()
    elif LEVEL_MODE:
        try:
            level_meter()
        except KeyboardInterrupt:
            raise
        except Exception as error:  # رسالة مفهومة في السجل بدل traceback مجرّد (والخروج بكود ≠ 0 عشان الواجهة تعرف)
            print(f"\n❌ فشل فتح المايك أو القياس: {type(error).__name__}: {error}")
            print("   لو في اجتماع (Teams/Zoom) شغّال: جرّب تقفل الاجتماع أو اختار المايك الصحيح من إعدادات الصوت، وراجع رقم المايك MIC_INDEX.")
            sys.exit(1)
    else:
        text = record_and_transcribe()
        print(f"\n🗣️ النص المفرغ من الصوت: '{text}'")
