"""قراءة وضبط مستوى إدخال المايك (الافتراضي للنظام): wpctl (PipeWire) وإن لم يعمل فـ pactl (PulseAudio أو pipewire-pulse).
المستوى يُمرَّر ويُرجَع ككسر من 0 إلى 1 (0.4 = 40%). لا يعتمد على أي مكتبة خارجية، فتستعمله الواجهة وفحص المايك والأوضاع."""
import os
import re
import shutil
import subprocess

WPCTL_SOURCE = "@DEFAULT_AUDIO_SOURCE@"
PACTL_SOURCE = "@DEFAULT_SOURCE@"
_ENV = dict(os.environ, LC_ALL="C")  # pactl يترجم مخرجاته حسب لغة النظام ("Stumm: ja")، فنطلب الإنجليزية ثابتة


def _run(args):
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=5, env=_ENV)
        return done.returncode, (done.stdout + done.stderr).strip()
    except FileNotFoundError:
        return 127, f"{args[0]} مش موجود"
    except subprocess.TimeoutExpired:
        return 124, f"{args[0]} اتأخر في الرد"


def hint() -> str:
    return "ثبّت pipewire-bin (wpctl) أو pulseaudio-utils (pactl)، وجرّب: wpctl status  أو  pactl info"


def get_volume():
    """يرجع (المستوى 0..1 أو None، مكتوم؟، اسم الأداة أو رسالة الخطأ)."""
    problems = []
    if shutil.which("wpctl"):
        code, out = _run(["wpctl", "get-volume", WPCTL_SOURCE])
        match = re.search(r"Volume:\s*([0-9.]+)", out)
        if code == 0 and match:
            return float(match.group(1)), "MUTED" in out, "wpctl"
        problems.append(out or "wpctl فشل")
    if shutil.which("pactl"):
        code, out = _run(["pactl", "get-source-volume", PACTL_SOURCE])
        match = re.search(r"(\d+)%", out)
        if code == 0 and match:
            _, mute_out = _run(["pactl", "get-source-mute", PACTL_SOURCE])
            return int(match.group(1)) / 100, bool(re.search(r"Mute:\s*yes", mute_out, re.I)), "pactl"
        problems.append(out or "pactl فشل")
    if not problems:
        problems.append("wpctl ولا pactl مش موجودين")
    return None, False, " | ".join(problems)


def set_volume(fraction: float):
    """يضبط المستوى. يرجع (نجح؟، اسم الأداة أو رسالة الخطأ)."""
    percent = max(0, min(100, round(fraction * 100)))
    problems = []
    if shutil.which("wpctl"):
        code, out = _run(["wpctl", "set-volume", WPCTL_SOURCE, f"{percent}%"])
        if code == 0:
            return True, "wpctl"
        problems.append(out or "wpctl فشل")
    if shutil.which("pactl"):
        code, out = _run(["pactl", "set-source-volume", PACTL_SOURCE, f"{percent}%"])
        if code == 0:
            return True, "pactl"
        problems.append(out or "pactl فشل")
    if not problems:
        problems.append("wpctl ولا pactl مش موجودين")
    return False, " | ".join(problems)


def unmute():
    problems = []
    if shutil.which("wpctl"):
        code, out = _run(["wpctl", "set-mute", WPCTL_SOURCE, "0"])
        if code == 0:
            return True, "wpctl"
        problems.append(out or "wpctl فشل")
    if shutil.which("pactl"):
        code, out = _run(["pactl", "set-source-mute", PACTL_SOURCE, "0"])
        if code == 0:
            return True, "pactl"
        problems.append(out or "pactl فشل")
    if not problems:
        problems.append("wpctl ولا pactl مش موجودين")
    return False, " | ".join(problems)


STEP_MIN, STEP_MAX = 1, 100  # كلمتا up/down: لا ينزل المايك تحت 1% (صفر = صمت تام) ولا يتجاوز 100%


def nudge_volume(delta_points: int):
    """يرفع/يخفض مستوى المايك الحالي بعدد نقاط مئوية (مثلاً +5 : من 40% إلى 45%).
    يرجع (نجح؟، النسبة قبل، النسبة بعد (المقروءة فعلاً من النظام)، مكتوم؟، رسالة أو اسم الأداة).
    لو المستوى عند الحد (1% أو 100%) ما يتغيّر ويرجع نجح=False برسالة توضّح ذلك."""
    volume, muted, detail = get_volume()
    if volume is None:
        return False, None, None, False, detail
    before = round(volume * 100)
    target = max(STEP_MIN, min(STEP_MAX, before + int(delta_points)))
    if target == before:
        edge = "أقصى مستوى (100%)" if delta_points > 0 else "أدنى مستوى (1%)"
        return False, before, before, muted, f"المايك أصلاً على {edge}"
    ok, tool = set_volume(target / 100)
    if not ok:
        return False, before, before, muted, tool
    now, muted_now, _ = get_volume()  # نقرأ الرقم الفعلي بعد الضبط (بعض الأجهزة تقرّبه)
    after = round(now * 100) if now is not None else target
    return True, before, after, muted_now, tool
