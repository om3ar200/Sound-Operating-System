"""audio_utils.py: تحويل معدل العينات (resample) بجودة عالية، بـ numpy فقط (بدون scipy ولا PyAV).

المرشّح: sinc بنافذة Kaiser (توهين ≥ 90 dB خارج النطاق، وتموّج مهمل داخله حتى 90% من نصف معدل الخرج)،
خطّي الطور، ويُحسب لكل طور كسري بدقة (فلا تُحدّ النسب: 48000→16000 و44100→16000 و22050→16000...).

الفرق عن طريقة «FFT على المقطع كله» التي كانت مستعملة (وهي مثالية للنغمات الثابتة وللوسط):
  • لا التفاف دائري: بداية المقطع ونهايته لا تتلوّثان ببعضهما. المقطع يبدأ وينتهي وسط الكلام لا في الصمت، فكانت
    أول 25 مللي ثانية (أول حرف من أمرك) تحمل خطأ ≈ -27 dB، وصارت ≈ -72 dB (قيسا مقابل إشارة معروفة تحليلياً).
  • الوسط والنغمات الثابتة: الطريقتان أدق من دقة int16 نفسها (≈ -96 dB)، فلا فرق مسموع هناك.
  • الثمن: أبطأ (≈ 25 مللي ثانية لكل 8 ثوانٍ على 48 كيلو، مقابل 5): لا يُلاحَظ بجانب زمن Whisper.
  • ملاحظة: التجاوز عند القفزات الحادة (≈ 8%) خاصية أي مرشح قريب من الجدار الصلب، وليس مما يحسّنه هذا المرشح.
"""
import math

import numpy as np

STOP_ATTEN_DB = 90.0   # توهين النطاق المحجوب
PASS_FRACTION = 0.90   # يبقى كما هو كل ما تحت 90% من نصف معدل الخرج، ويُحجب كل ما فوق نصف المعدل نفسه
_CHUNK = 4096          # عدد عينات الخرج في كل دفعة (للمسار العام)
_cache = {}


def _bank(up: int, down: int, rate_in: int):
    """جدول المرشحات: صف لكل طور كسري (up صفاً)، مع عدد العينات على كل جانب. يُحفظ في ذاكرة مؤقتة."""
    key = (up, down, rate_in)
    if key in _cache:
        return _cache[key]
    rate_out = rate_in * up / down
    nyq = 0.5 * min(rate_in, rate_out)
    f_pass, f_stop = PASS_FRACTION * nyq, nyq
    cutoff = 0.5 * (f_pass + f_stop) / rate_in                   # نقطة -6 dB بالدورات لكل عينة دخل
    dw = 2.0 * math.pi * (f_stop - f_pass) / rate_in               # عرض منطقة الانتقال (راديان/عينة)
    beta = 0.1102 * (STOP_ATTEN_DB - 8.7)
    half = int(math.ceil((STOP_ATTEN_DB - 7.95) / (2.285 * dw) / 2.0)) + 1
    offsets = np.arange(-half + 1, half + 1)                      # 2*half عينة دخل حول موضع الخرج
    bank = np.empty((up, 2 * half), dtype=np.float32)
    for phase in range(up):
        d = offsets - phase / up                                  # المسافة من موضع الخرج الكسري
        window = np.i0(beta * np.sqrt(np.clip(1.0 - (d / half) ** 2, 0.0, None))) / np.i0(beta)
        h = 2.0 * cutoff * np.sinc(2.0 * cutoff * d) * window
        bank[phase] = h / h.sum()                                 # كسب DC = 1 تماماً لكل طور
    _cache[key] = (bank, half)
    return bank, half


def _pad(x: np.ndarray, left: int, right: int) -> np.ndarray:
    """حشو انعكاسي (يحفظ الاستمرارية وسط الكلام)؛ المقطع الأقصر من الحشو يُمدَّد بآخر قيمة."""
    return np.pad(x, (left, right), mode="reflect" if len(x) > max(left, right) else "edge")


def _generic(xp, bank, half, up, down, n_out):
    """كل عينة خرج بطورها الكسري. xp[half + 1 + n] = x[n]."""
    out = np.empty(n_out, dtype=np.float32)
    offsets = np.arange(-half + 1, half + 1)
    for s in range(0, n_out, _CHUNK):
        kk = np.arange(s, min(s + _CHUNK, n_out), dtype=np.int64) * down
        window = xp[(half + 1) + (kk // up)[:, None] + offsets[None, :]]
        out[s:s + len(kk)] = np.einsum("ij,ij->i", window, bank[kk % up])
    return out


def _integer_decimation(xp, bank, half, down, n_out):
    """تخفيض صحيح (48000→16000): مرشح واحد متماثل، فالتفاف FFT ثم كل down-ية."""
    h = bank[0].astype(np.float64)
    size = 1 << int(math.ceil(math.log2(len(xp) + len(h))))
    conv = np.fft.irfft(np.fft.rfft(xp, size) * np.fft.rfft(h, size), size)
    # h متماثل حول الفهرس half-1، فالارتباط يساوي الالتفاف: y[k] = conv[(half+1) + k*down + half - 1]
    return conv[(half + 1) + down * np.arange(n_out) + (half - 1)].astype(np.float32)


def resample(x, rate_in: int, rate_out: int = 16000) -> np.ndarray:
    """تحويل معدل عينات إشارة أحادية إلى rate_out. يرجع float32 جديداً."""
    x = np.asarray(x, dtype=np.float32)
    if rate_in == rate_out or len(x) < 2:
        return x.copy()
    g = math.gcd(int(rate_in), int(rate_out))
    up, down = int(rate_out) // g, int(rate_in) // g
    n_out = int(round(len(x) * rate_out / rate_in))
    bank, half = _bank(up, down, int(rate_in))
    xp = _pad(x, half + 1, half + down + 1)
    if up == 1:
        return _integer_decimation(xp, bank, half, down, n_out)
    return _generic(xp, bank, half, up, down, n_out)


def legacy_resample(x, rate_in: int, rate_out: int = 16000) -> np.ndarray:
    """الطريقة القديمة (FFT على المقطع كله): تُبقى للمقارنة فقط في  python final_code.py --ab ، لا يستعملها البرنامج."""
    x = np.asarray(x, dtype=np.float32)
    if rate_in == rate_out or len(x) < 2:
        return x.copy()
    n_out = int(round(len(x) * rate_out / rate_in))
    spec = np.fft.rfft(x)
    out = np.zeros(n_out // 2 + 1, dtype=spec.dtype)
    m = min(len(spec), len(out))
    out[:m] = spec[:m]
    if n_out % 2 == 0 and m == len(out):
        out[-1] = 0
    return (np.fft.irfft(out, n=n_out) * (n_out / len(x))).astype(np.float32)
