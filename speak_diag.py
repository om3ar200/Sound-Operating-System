"""speak_diag.py: تشخيص صوت ديف لما يقطع أو ما يتفهمش.   python speak_diag.py   (أو  --no-play  لتوليد الملفات وتحليلها بس)

بيجاوب على 3 أسئلة:
  1) أي محرك صوت شغّال فعلاً عندك (Piper ولا espeak-ng ولا spd-say)؟  ← لو espeak يبقى الصوت آلي بطبعه.
  2) هل القطع موجود في **ملف الصوت نفسه** (التوليد)؟  ← بيحلل الملف ويطبع أي فجوات صمت جوّا الكلام.
  3) لو الملف سليم: هل القطع من **التشغيل** (paplay / aplay)؟  ← بيشغّل نفس الملف بكل مشغّل وبيقولك أنهي واحد تسمعه.
وبيجرّب جملتين: عربي بسيط، واسم لاتيني ورقم (الأسماء اللاتينية والأرقام ما بيعرفش محرك الصوت العربي ينطقها غالباً).
"""
import os
import shutil
import subprocess
import sys
import tempfile
import wave

import numpy as np

import speak

OUT = os.path.join(tempfile.gettempdir(), "sound_os_diag")
TESTS = [
    ("عربي بسيط", "تم إنشاء فولدر باسم تجربة"),
    ("اسم لاتيني ورقم", speak.describe("touch test1.txt")),
    ("جملة طويلة", speak.describe('mkdir "projects" && touch projects/notes.txt && ls')),
]
FRAME = 0.02          # تحليل كل 20 ملّي ثانية
MIN_GAP = 0.30        # أي صمت جوّا الكلام أطول من كده يتطبع (الوقفة الطبيعية عند الفاصلة حوالي 0.2 إلى 0.4)


def analyse(path):
    """يرجع (المدة، [(بداية الفجوة، طولها) ...]) أو None لو الملف مش 16-bit."""
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2:
            return None
        rate, channels = w.getframerate(), w.getnchannels()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
    if channels > 1:
        x = x.reshape(-1, channels).mean(axis=1)
    size = max(1, int(rate * FRAME))
    n = len(x) // size
    if n == 0:
        return len(x) / rate, []
    rms = np.sqrt((x[: n * size].reshape(n, size) ** 2).mean(axis=1))
    voiced = rms > 0.06 * rms.max()
    idx = np.flatnonzero(voiced)
    if idx.size == 0:
        return len(x) / rate, []
    first, last = idx[0], idx[-1]  # الصمت قبل أول كلام وبعد آخره (الحشو المضاف) مش فجوة
    gaps, run, start = [], 0, 0
    for i in range(first, last + 1):
        if not voiced[i]:
            if run == 0:
                start = i
            run += 1
        else:
            if run * FRAME >= MIN_GAP:
                gaps.append((start * FRAME, run * FRAME))
            run = 0
    return len(x) / rate, gaps


def make_piper(text, wav):
    model = next((m for m in speak.PIPER_MODELS if os.path.exists(m) and os.path.exists(m + ".json")), None)
    if not model:
        return False, "مفيش موديل Piper في فولدر voices (شغّل ./setup_voice.sh)"
    attempts = [[sys.executable, "-m", "piper", "-m", model, "-f", wav]]
    if shutil.which("piper"):
        attempts.append(["piper", "--model", model, "--output_file", wav])
    last = ""
    for command in attempts:
        for extra in (speak.PIPER_EXTRA_ARGS, []):
            try:
                done = subprocess.run(command + extra, input=text.encode("utf-8"), capture_output=True, timeout=90)
            except (OSError, subprocess.TimeoutExpired) as error:
                last = str(error)
                break
            if done.returncode == 0 and os.path.exists(wav) and os.path.getsize(wav) > 1000:
                return True, os.path.basename(model)
            lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
            last = lines[-1] if lines else "فشل بدون رسالة"
    return False, f"Piper ما ولّدش صوت: {last}"


def make_espeak(text, wav):
    exe = shutil.which("espeak-ng") or shutil.which("espeak")
    if not exe:
        return False, "espeak-ng مش مثبّت"
    cmd = [exe, "-v", speak.ESPEAK_VOICE, "-s", str(speak.ESPEAK_SPEED), "-g", str(speak.ESPEAK_GAP), "-w", wav, "--", text]
    done = subprocess.run(cmd, capture_output=True, timeout=60)
    ok = done.returncode == 0 and os.path.exists(wav) and os.path.getsize(wav) > 1000
    return ok, f"{os.path.basename(exe)} صوت {speak.ESPEAK_VOICE} سرعة {speak.ESPEAK_SPEED} فاصل {speak.ESPEAK_GAP}"


def play(path):
    for name in ("paplay", "aplay"):
        exe = shutil.which(name)
        if not exe:
            continue
        print(f"      ▶ تشغيل بـ {name} ... (لاحظ: هل بيقطع؟)")
        cmd = [exe, "-q", path] if name == "aplay" else [exe, path]
        subprocess.run(cmd, capture_output=True, timeout=60)


def main():
    play_it = "--no-play" not in sys.argv
    os.makedirs(OUT, exist_ok=True)
    print("🔎 محركات الصوت المتاحة:")
    print(f"   الأول في الترتيب (اللي بيتستعمل فعلاً): {speak.available_engine() or 'ولا واحد!'}")
    print(f"   Piper: {'✅' if any(os.path.exists(m) for m in speak.PIPER_MODELS) else '❌ (مفيش موديل في voices/)'} | "
          f"espeak-ng: {'✅' if shutil.which('espeak-ng') or shutil.which('espeak') else '❌'} | "
          f"paplay: {'✅' if shutil.which('paplay') else '❌'} | aplay: {'✅' if shutil.which('aplay') else '❌'}")
    makers = (("piper", make_piper), ("espeak-ng", make_espeak))
    for title, text in TESTS:
        print(f"\n━━ {title}: «{text}»")
        for engine, maker in makers:
            wav = os.path.join(OUT, f"{engine}_{abs(hash(title)) % 10000}.wav")
            try:
                ok, info = maker(text, wav)
            except Exception as error:  # التشخيص ما يقفش على محرك بايظ
                ok, info = False, str(error)
            if not ok:
                print(f"   {engine}: ⛔ {info}")
                continue
            result = analyse(wav)
            if result is None:
                print(f"   {engine}: ({info}) الملف مش 16-bit، ما حلّلتوش — {wav}")
            else:
                seconds, gaps = result
                verdict = "✅ مفيش فجوات صمت جوّا الكلام" if not gaps else "⚠️ فجوات: " + "، ".join(f"عند {s:.1f}ث لمدة {d:.2f}ث" for s, d in gaps)
                print(f"   {engine}: {info} | المدة {seconds:.1f}ث | {verdict}\n      الملف: {wav}")
            if play_it:
                play(wav)
    print("\n📋 التفسير:\n"
          "   • فجوات في تحليل الملف ← القطع من **التوليد** (المحرك نفسه): جرّب Piper بدل espeak، أو غيّر ESPEAK_GAP إلى 0 في speak.py.\n"
          "   • الملف سليم لكن بتسمعه بيقطع ← القطع من **التشغيل** (كارت الصوت/PipeWire): قارن paplay بـ aplay.\n"
          "   • الجملة العربية البسيطة سليمة والجملة اللي فيها اسم لاتيني/رقم بتتلخبط ← المشكلة في نطق الأسماء اللاتينية والأرقام.\n"
          "   • الكل سليم هنا لكن بيقطع جوّا البرنامج ← ابعتلي الجملة اللي بتتقطع بالظبط والسطر 🔊 اللي اتطبع قبلها.")


if __name__ == "__main__":
    main()
