"""Sound Operating System: تشغيل المشروع كله من هذا الملف.

    الصوت (Whisper)  ←  نص  ←  Qwen المحلي (Ollama)  ←  أمر Bash  ←  التحقق (validator)  ←  التنفيذ (terminal.py؛ أوامر الحذف تسأل y/n أولاً)

    python main.py --enroll  تسجيل بصمة صوتك لكلمة التنبيه وكلمات الأوامر وأسماء أوضاع المايك (مرة واحدة، دقيقتان تقريباً)
    python main.py --enroll-modes  تسجيل الكلمات الناقصة فقط (أسماء أوضاع المايك الجديدة وكلمات «واجهة» و«الراوي» و«up» و«down») دون إعادة باقي البصمة
    python main.py           يستمع لكلمة التنبيه (WAKE_WORDS في wake_word.py) ثم يسجّل أمرك
                             وأثناء الانتظار تقدر تقول كلمات الأوامر (VOICE_COMMANDS في wake_word.py):
                               «تسجيل»  ← إعادة تسجيل البصمة (كرّرها للتأكيد)
                               «حساسية» ← فحص حساسية المايك (صفارة حادة = عالٍ، غليظة = منخفض)
                               «واجهة»  ← يفتح الواجهة ويوقف المساعد التلقائي ليتحرر المايك (بلا أي صوت)
                               «الراوي» ← يقلب شرح الأمر بالصوت: تشغيل = نغمتان صاعدتان، إيقاف = نغمتان هابطتان
                               «جديد» ← يسجّل الكلمات الناقصة بس (زي --enroll-modes) دون المساس بباقي البصمة
                               «up» / «down» ← يرفع / يخفض مستوى المايك 5% عن الحالي ويظهر الرقم في خانة «الحالي» بالواجهة فوراً
    بعد كل أمر يشرح صوت رجل ماذا فعل (speak.py)؛ يوقفه ويشغّله زر «شرح الأمر بالصوت» في الواجهة. التثبيت:  ./setup_voice.sh
    python main.py --enter   اضغط Enter لتتكلم، أو اكتب الأمر نصاً
    python main.py --text    كتابة فقط (بدون تحميل Whisper؛ مفيد لاختبار الذكاء الاصطناعي وحده)
    أضف --dry لأي وضع: يولّد الأمر ويتحقق منه فقط بدون تنفيذ (لاختبار الذكاء الاصطناعي دون فتح برامج)
"""
import ast
import inspect
import os
import sys
import time

from ai_command import LLMError, check_llm, generate_bash, warm_up
import robot_signal
import speak
from terminal import Terminal
from validator import MAX_COMMANDS, split_commands, validate_bash
from ai_command import is_code_request, generate_project
from validator import validate_project_payload
from terminal import execute_project_write

VERSION = "v39 (المحاولة التانية لكل الكلمات: ساوند والإلغاء والأوامر والأوضاع + فلاتر ضد التفعيل بالغلط)"
HERE = os.path.dirname(os.path.abspath(__file__))
DRY_RUN = False  # --dry: الأمر يُولَّد ويُتحقَّق منه فقط ولا يُنفَّذ


def load_voice():
    """يرجع وحدة الصوت (final_code.py، أو voice_assistant.py إن لم يوجد).
    تحميل Whisper يحدث هنا (عند الاستيراد)، لذلك لا يحدث في وضع --text ولا --enroll."""
    try:
        import final_code as voice
    except ModuleNotFoundError as error:
        if error.name != "final_code":
            raise
        import voice_assistant as voice
    return voice


def read_mic_index():
    """يقرأ MIC_INDEX من ملف الصوت دون استيراده (الاستيراد يحمّل Whisper، ولا حاجة له عند تسجيل البصمة)."""
    for name in ("final_code.py", "voice_assistant.py"):
        path = os.path.join(HERE, name)
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for node in tree.body:
                if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "MIC_INDEX" for t in node.targets):
                    return ast.literal_eval(node.value)
        except (OSError, SyntaxError, ValueError):
            pass
    return None

if is_code_request(user_text):
        data = generate_project(user_text)
        if not data:
            print("❌ تعذر توليد المشروع")
            robot_signal.send("oops", "تعذر توليد الكود")
            speak_result("تعذر توليد الكود، حاول مرة أخرى")
            return
        ok, msg = validate_project_payload(data)
        if not ok:
            print(f"🚫 مرفوض أمنياً: {msg}")
            robot_signal.send("oops", msg)
            speak_result("تم رفض المشروع لأسباب أمنية")
            return
        if DRY_RUN:
            print(f"[DRY] سيتم إنشاء المشروع: {data['project_name']} ({len(data['files'])} ملفات)")
            return
        code, project_path = execute_project_write(data)
        print(f"✅ تم إنشاء المشروع في: {project_path}")
        robot_signal.send("happy", f"تم إنشاء {data['project_name']}")
        speak_result("تم إنشاء المشروع بنجاح")
        return
    
def process(user_text: str) -> None:
    """نص المستخدم ← أمر Bash ← تحقق ← تنفيذ عبر Terminal (إلا في وضع --dry)."""
    robot_signal.send("thinking", "بحوّل كلامك لأمر...", user_text)  # الروبوت في الواجهة (لا يطبع شيئاً خارجها)
    bash_command = generate_bash(user_text)

    print("\nGenerated Bash:")
    print(bash_command)

    if validate_bash(bash_command):
        print("\nValidation: APPROVED")
        if DRY_RUN:
            print("(وضع --dry: لم يُنفَّذ الأمر)")
            robot_signal.send("happy", "الأمر اتوافق عليه", "وضع تجريبي (--dry): ما نفّذتوش")
        else:
            robot_signal.send("working", "الأمر اتوافق عليه، بنفّذ...", bash_command.strip().splitlines()[0][:90] if bash_command.strip() else "")
            code = Terminal(bash_command)
            text = speak.describe_result(bash_command, code)
            # الروبوت بيقول بالظبط الجملة اللي الصوت بيشرحها (حتى لو الشرح الصوتي متوقف): فرحان لو نجح، متضايق لو فشل
            robot_signal.send("happy" if code == 0 else "oops", text, "" if code == 0 else f"كود الخروج {code}")
            speak_result(text)
    else:
        print("\nValidation: REJECTED")
        names = [(command.split() or [""])[0] for command in split_commands(bash_command)]
        if bash_command == "UNSUPPORTED":
            reason = "الطلب ليس أمر نظام مدعوماً"
        elif any(name in ("rm", "rmdir") for name in names):
            reason = "الحذف مسموح لملف أو فولدر فاضي واحد فقط في الطلب، بدون -r/-f ولا * ولا مسار خارج المجلد الحالي"
        elif len(names) > MAX_COMMANDS:
            reason = f"أقصى عدد أوامر في الطلب الواحد {MAX_COMMANDS}"
        else:
            reason = "الأمر خارج الأوامر المسموحة في validator.py"
        print(f"({reason})")
        text = "لم أفهم الأمر" if bash_command == "UNSUPPORTED" else "الأمر غير مسموح"
        robot_signal.send("confused" if bash_command == "UNSUPPORTED" else "sad", text, reason)  # يزعل: الأمر غير مسموح
        speak_result(text)


def speak_result(text: str) -> bool:
    """ينطق الجملة بصوت ديف، إلا إن أوقفه الزر في الواجهة أو كلمة «الراوي». لا يوقف البرنامج أبداً عند أي مشكلة في الصوت.
    يرجع True لو نطقها فعلاً."""
    if DRY_RUN or not text or not speak.is_enabled():
        return False
    try:
        print(f"🔊 {text}")
        if speak.say(text):
            return True
        print("(لا يوجد محرك صوت: شغّل ./setup_voice.sh أو ثبّت espeak-ng)")
    except Exception as error:
        print(f"(تعذّر النطق: {error})")
    return False


def announce(mood: str, text: str = "", sub: str = "", beep_name=None, spoken=None) -> None:
    """رد فعل واحد على مرحلة، بالترتيب: (1) الصفارة دايماً (ديف بيتحرك كأنه هو اللي بيصفّر)، (2) الجملة تظهر في فقاعته،
    (3) لو «صوت ديف» شغّال (كلمة «الراوي» أو مفتاح الواجهة) بينطقها بصوته. لو الصوت متوقف: الصفارة والكلام المكتوب فاضلين زي ما هم."""
    if beep_name:
        from wake_word import beep
        beep(beep_name)
    robot_signal.send(mood, text, sub)
    speak_result(text if spoken is None else spoken)  # spoken: صيغة أقصر/مختلفة للنطق (مثلاً من غير اسم وضع المايك، لأن المايك ممكن يلقطه بالصدى)


def command_cooldown(kind: str) -> float:
    """أقل مدة (ثواني) بين مرتين لنفس الكلمة الصوتية. بتمنع تكرار وضع أو أمر ورا بعض لو اتلقط بالصدى أو بالغلط.
    ساوند وup/down بلا انتظار (ممكن تتكرر عمداً)."""
    if kind in ("wake", "up", "down"):
        return 0.0
    return 8.0 if kind.startswith("mode:") else 3.0


def handle(user_text: str) -> None:
    try:
        process(user_text)
    except KeyboardInterrupt:
        print("\nتم إلغاء الطلب.")
    except Exception as error:
        print(f"\nError: {error}")
        print("You can try another command.")


def record_command(voice, source=None, audio=None):
    """يعالج الأمر بكود الصوت. يرجع النص، أو "" إن لم يُفهم الكلام، أو None عند الإلغاء/الخطأ (طُبعت الرسالة).
    audio: تسجيل جاهز التقطناه في وضع كلمة التنبيه. source: مايك مفتوح أصلاً. بدونهما يفتح كود الصوت المايك بنفسه."""
    try:
        if audio is not None:
            return voice.record_and_transcribe(audio=audio)
        if source is None:
            return voice.record_and_transcribe()
        return voice.record_and_transcribe(source=source)
    except KeyboardInterrupt:
        print("\nتم إلغاء التسجيل.")
    except Exception as error:
        print(f"\nError (voice): {type(error).__name__}: {error}")
    return None


def make_detector(voice):
    """يرجع (كاشف كلمة التنبيه، كاشف كلمة الإلغاء) حسب WAKE_METHOD. أيٌّ منهما قد يكون None إن لم تُسجَّل البصمة بعد."""
    import wake_word

    wake, cancel = wake_word.load_detectors()
    print(f"📂 بصمة الصوت: {wake_word.WAKE_TEMPLATE_FILE} ({'موجودة' if wake or cancel else 'غير موجودة بعد'})")
    if wake_word.WAKE_METHOD == "asr":
        shared = getattr(voice, "whisper_model", None)
        if shared is not None and wake_word.WAKE_MODEL_SIZE == getattr(voice, "MODEL_SIZE", None):
            # نفس حجم نموذج الأوامر: نستخدم النموذج المحمّل أصلاً بدل تحميل نسخة ثانية (لا ذاكرة إضافية)
            print(f"♻️ نموذج كلمة التنبيه هو نفسه نموذج الأوامر ({wake_word.WAKE_MODEL_SIZE})")
            return wake_word.AsrDetector(shared), cancel
        return wake_word.AsrDetector(wake_word.load_wake_model(cpu_threads=getattr(voice, "CPU_THREADS", 0))), cancel
    return wake, cancel


def run_level_check(voice, listener) -> None:
    """كلمة «حساسية»: يفحص مستوى المايك على المايك المفتوح أصلاً (الصفارات ترشد المستخدم دون نظر)."""
    if "source" not in inspect.signature(voice.level_meter).parameters:
        print("\n❌ نسخة final_code.py عندك قديمة: تلزم النسخة الجديدة (فيها level_meter(source=...)).")
        return
    print("\n🎚️ فحص حساسية المايك: اصمت حتى تسمع صفارة «ابدأ الكلام»...")
    robot_signal.send("working", "بفحص المايك...", "اسكت لحد ما تسمع صفارة «ابدأ الكلام»")
    listener.flush()
    gui_level("start")
    try:
        voice.level_meter(source=listener.source)
    except KeyboardInterrupt:
        print("\nتم إيقاف الفحص.")
    except Exception as error:
        print(f"\nError (level): {type(error).__name__}: {error}")
    finally:
        gui_level("end")
    listener.flush()


def run_mic_mode(listener, name: str) -> None:
    """نطق اسم وضع مايك (مثل «المترو»): يضبط مستوى المايك ثم صفارتان (نفس جهارة صفارة ساوند)."""
    import mic_modes
    from wake_word import beep

    ok, message, applied = mic_modes.apply_mode(name)
    print(f"\n{'🎚️' if ok else '❌'} {message}")
    # الفقاعة بتكتب الرسالة كاملة، لكن ديف ما بينطقش اسم الوضع (احتياط: لو الصوت شغّال ما نخليش المايك يلقط الاسم). التفعيل الغلط من غير صوت ديف علاجه فلاتر wake_word.speech_shape
    announce("happy" if ok else "oops", message, "", "mode" if ok else "low",
             spoken=f"تم تفعيل الوضع. المايك على {applied}%" if ok else None)
    listener._noise_adjusted = False  # مستوى المايك اتغيّر: نعيد قياس الضوضاء مرة واحدة
    listener.flush()  # نرمي صدى الكلمة والصفارتين حتى لا يُحسبا كلاماً


def run_enroll_new_by_voice(listener) -> None:
    """كلمة «جديد»: تسجّل نطق الكلمات الناقصة فقط (up/down/أسماء أوضاع جديدة...) وتبقي باقي البصمة كما هي. بلا تأكيد لأنها لا تمسح شيئاً."""
    import wake_word
    from wake_word import beep

    beep()  # نفس صوت «ساوند»: وصل الأمر، والتسجيل يبدأ
    listener.flush()
    try:
        missing = [k for k in {**wake_word.VOICE_COMMANDS, **__import__("mic_modes").voice_words()} if k not in listener.command_detectors]
        robot_signal.send("working", "بسجّل الكلمات الجديدة...", "اتبع التعليمات في السجل")
        if missing:
            gui_sub("enroll", "start", "modes")
        try:
            wake_word.enroll_modes(listener)  # الناقص فقط، ويحدّث listener.command_detectors فوراً
        finally:
            if missing:
                gui_sub("enroll", "end")
        if missing:
            print("\n✅ تم تسجيل الكلمات الجديدة (باقي بصمتك زي ما هي)، نكمل الاستماع.")
            announce("happy", "تم تسجيل الكلمات الجديدة", "باقي بصمتك زي ما هي", "ok")
        else:
            print("\nℹ️ مفيش كلمات ناقصة: كل الكلمات مسجّل نطقها.")
            announce("happy", "كل الكلمات مسجّل نطقها بالفعل", "", "low")
    except KeyboardInterrupt:
        print("\nتم إلغاء التسجيل (بصمتك القديمة باقية).")
    except Exception as error:
        print(f"\nError (enroll-new): {error}\n(بصمتك القديمة باقية)")
        beep("low")
    listener.flush()


def run_enroll_by_voice(listener) -> None:
    """كلمة «تسجيل»: تُعيد تسجيل البصمة بعد تأكيدها بتكرار الكلمة (حتى لا تُمسح البصمة بالخطأ)."""
    import wake_word
    from wake_word import beep

    seconds = wake_word.ENROLL_CONFIRM_SECONDS
    word = wake_word.VOICE_COMMANDS["enroll"]
    beep()  # نفس صوت «ساوند»
    listener.flush()  # نرمي صدى الكلمة والصفارة قبل ما نسمع تأكيدك
    if seconds > 0:
        print(f"\n🆕 سمعت «{word}». كرّرها خلال {seconds:g} ث لتأكيد إعادة تسجيل البصمة...")
        robot_signal.send("ask", f"عايز تعيد تسجيل بصمتك؟ كرّر «{word}» لو أيوه", f"عندك {seconds:g} ثانية")
        if not listener.confirm("enroll", seconds):
            print("↩️ لم تؤكد، تم تجاهل الطلب.")
            beep("low")
            return
        beep("high")
    listener.flush()
    try:
        robot_signal.send("working", "بسجّل صوتك...", "اتبع التعليمات في السجل")
        gui_sub("enroll", "start")
        try:
            listener.detector, listener.cancel_detector = wake_word.enroll(listener)
        finally:
            gui_sub("enroll", "end")
        print("\n✅ تم تحديث البصمة، نكمل الاستماع.")
        announce("happy", "اتحدّثت بصمتك!", "", "start")
    except KeyboardInterrupt:
        print("\nتم إلغاء التسجيل (بصمتك القديمة باقية).")
    except Exception as error:
        print(f"\nError (enroll): {error}\n(بصمتك القديمة باقية)")
        beep("low")
    listener.flush()


SERVICE = "sound-os"
MIC_STEP_PERCENT = 5  # كل «up» / «down» بتغيّر مستوى المايك بالقدر ده (نقاط مئوية: 40% ← 45%)


def gui_goto(tab: str) -> None:
    """لو main.py شغّال من داخل الواجهة: يطلب منها تفتح التبويب (main / level / enroll). خارج الواجهة لا يطبع شيئاً."""
    if os.environ.get("SOUND_OS_FROM_GUI"):
        print(f"🧭 GUI:{tab}", flush=True)


def gui_sub(name: str, state: str, extra: str = "") -> None:
    """كلمة صوتية بتشغّل شغلة جوّا main.py (حساسية = level، تسجيل/جديد = enroll): يبلّغ الواجهة ببدايتها ونهايتها (start / end)
    لتعرض شاشتها الحيّة (العدّاد أو تقدّم التسجيل) في تبويبها. خارج الواجهة لا يطبع شيئاً."""
    if os.environ.get("SOUND_OS_FROM_GUI"):
        print(f"🧭 GUI:{name}-{state}" + (f":{extra}" if extra else ""), flush=True)


def gui_level(state: str) -> None:
    gui_sub("level", state)


def gui_mic(percent, muted=False) -> None:
    """لو main.py شغّال من داخل الواجهة: يبعت لها الرقم الجديد لتحدّث خانة «الحالي» فوراً (بدون انتظار التحديث الدوري)."""
    if os.environ.get("SOUND_OS_FROM_GUI") and percent is not None:
        print(f"🧭 GUI:mic={int(percent)}{':muted' if muted else ''}", flush=True)


def run_mic_step(listener, direction: str) -> None:
    """كلمة «up» / «down»: يرفع/يخفض مستوى المايك MIC_STEP_PERCENT% عن الحالي، يفتح تبويب «اختبار المايك» في الواجهة
    (ويفضل فيه لو كان مفتوحاً)، ويحدّث خانة «الحالي» فوراً. صفارتان صاعدتان = اترفع، هابطتان = اتخفض، غليظة = مش ممكن."""
    import mic_control
    from wake_word import beep

    sign = 1 if direction == "up" else -1
    gui_goto("level")  # الواجهة تنتقل لتبويب «اختبار المايك» (لو هو الحالي أصلاً بيفضل فيه)
    ok, before, after, muted, detail = mic_control.nudge_volume(sign * MIC_STEP_PERCENT)
    if ok:
        print(f"\n🎚️ {'⬆️ up' if sign > 0 else '⬇️ down'}: المايك {before}% ← {after}%" + (" (مكتوم 🔇)" if muted else ""))
        gui_mic(after, muted)
        announce("happy", f"{'رفعت' if sign > 0 else 'خفضت'} المايك لـ {after}%", f"كان {before}%" + (" (مكتوم)" if muted else ""), direction)
    else:
        print(f"\n❌ {detail}")
        gui_mic(after, muted)  # لو وصل للحد نعرض الرقم الحالي برضه
        announce("oops", str(detail)[:120], "", "low")
    listener._noise_adjusted = False  # مستوى المايك اتغيّر: نعيد قياس الضوضاء مرة واحدة
    listener.flush()  # نرمي صدى الكلمة والصفارة حتى لا يُحسبا كلاماً


def open_gui_and_free_mic() -> bool:
    """كلمة «واجهة»: تفتح الواجهة وتحرر المايك لها بإيقاف المساعد التلقائي. بلا أي صفارة أو صوت.
    True = الواجهة اتفتحت (ويلزم نخرج من main.py ليتحرر المايك)، False = تعذّر فتحها فنكمل الاستماع كما نحن."""
    import shutil
    import subprocess

    try:
        subprocess.Popen(["/bin/bash", os.path.join(HERE, "gui.sh")], cwd=HERE, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as error:
        print(f"\n❌ تعذّر فتح الواجهة: {error}")
        return False
    print("\n🖥️ فتحت الواجهة")
    if shutil.which("systemctl"):
        try:
            out = subprocess.run(["systemctl", "--user", "show", SERVICE, "-p", "ActiveState", "-p", "MainPID"],
                                 capture_output=True, text=True, timeout=5).stdout
            info = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
            # لو إحنا نفس عملية الخدمة (run_main.sh بيعمل exec) يكفي أن نخرج بكود 0 فتتوقف دون إعادة تشغيل.
            # لو شغّالين يدوياً من تيرمينال والخدمة نسخة تانية ماسكة المايك: نوقفها.
            if info.get("ActiveState") in ("active", "activating", "reloading") and info.get("MainPID") != str(os.getpid()):
                subprocess.run(["systemctl", "--user", "stop", SERVICE], capture_output=True, text=True, timeout=15)
                print("⏹ وقّفت المساعد التلقائي")
        except (OSError, subprocess.SubprocessError):
            pass
    return True


def wake_loop(voice, detector, cancel_detector=None) -> int:
    """كلمة التنبيه ← صوت تنبيه ← التقاط الأمر (يتوقف عند انتهاء كلامك، ويُلغى إن قلت كلمة الإلغاء) ← الذكاء الاصطناعي.
    المايك يُفتح مرة واحدة ويبقى مفتوحاً: إعادة فتحه بعد كل أمر كانت تفشل (أجهزة hw حصرية وأرقام تتغيّر)."""
    import wake_word
    from wake_word import WAKE_WORDS, WakeListener, beep

    params = inspect.signature(voice.record_and_transcribe).parameters
    if "source" not in params or "audio" not in params:
        print("\n❌ نسخة final_code.py عندك قديمة: تلزم النسخة الجديدة من الـ zip (فيها record_and_transcribe(source=None, audio=None)).")
        return 1

    try:
        extras = wake_word.load_extra_detectors()
        with WakeListener(detector, getattr(voice, "MIC_INDEX", None), cancel_detector, extras) as listener:
            if listener.detector is None:
                print("\n🆕 لم تُسجَّل بصمة كلمة التنبيه بعد، سنسجّلها الآن (دقيقتان تقريباً).")
                listener.detector, listener.cancel_detector = wake_word.enroll(listener)
            else:
                current = wake_word.mic_name(listener.source)
                saved = getattr(listener.detector, "mic", "")
                if saved and saved != current:
                    print(f"⚠️ البصمة سُجّلت على مايك آخر ({saved}) والمايك الحالي ({current}).")
                    print("   إن لم تلتقط كلمتك جيداً أعد التسجيل بـ:  python main.py --enroll")
                if not listener.command_detectors and wake_word.VOICE_COMMANDS:
                    words = " و".join(f"«{w}»" for w in wake_word.VOICE_COMMANDS.values())
                    print(f"ℹ️ كلمات الأوامر {words} غير مسجّلة بعد: شغّل  python main.py --enroll  لتسجيلها.")
                import mic_modes
                missing = [w for k, w in wake_word.VOICE_COMMANDS.items() if k not in listener.command_detectors]
                missing_modes = [w for k, w in mic_modes.voice_words().items() if k not in listener.command_detectors]
                if missing and listener.command_detectors:
                    print(f"ℹ️ كلمة الأمر {' و'.join('«' + w + '»' for w in missing)} لم يُسجَّل نطقها بعد: شغّل  python main.py --enroll-modes  (بيسجّل الناقص بس)")
                if missing_modes and listener.command_detectors:
                    print(f"ℹ️ أوضاع المايك {' و'.join('«' + w + '»' for w in missing_modes)} لم يُسجَّل نطقها بعد: شغّل  python main.py --enroll-modes")
                if listener.cancel_detector is None and wake_word.ENROLL_CANCEL:
                    print(f"ℹ️ كلمة الإلغاء «{wake_word.CANCEL_WORD}» غير مسجّلة بعد (اختياري): شغّل  python main.py --enroll  لتسجيلها.")

            print("\n🔔 جاهز (ثلاث نغمات صاعدة، وبعدها ديف لو صوته شغّال)")  # يظهر في سجل الواجهة وjournalctl: لو السطر ده ظاهر وما سمعتش حاجة تبقى المشكلة في تشغيل الصوت
            announce("happy", "جاهز! أنا ديف", f"قول «{WAKE_WORDS[0]}» وبعدها أمرك", "ready")  # «ready»: ثلاث نغمات صاعدة تعرّف المستخدم أن المساعد اشتغل (خصوصاً مع التشغيل التلقائي بلا شاشة)
            listener.flush()
            last_seen = {}  # آخر مرة اتلقطت فيها كل كلمة أمر (لمنع التكرار السريع)
            try:  # اختصارات الكيبورد (shortcuts.py): الواجهة أو trigger.py بيبعتوا للمساعد زي ما لو قلت الكلمة
                import shortcuts
                shortcuts.install()
                if shortcuts.start_server():
                    count = len(shortcuts.load())
                    print(f"⌨️ اختصارات الكيبورد شغّالة ({count} اختصار)" + ("" if count else ": اضبطها من تبويب «اختصارات الكيبورد» في الواجهة"))
                    shortcuts.start_key_listener()  # Enter + المفتاح في أي برنامج، حتى والواجهة مقفولة
                    print(shortcuts.key_listener_message())
                else:
                    print("ℹ️ اختصارات الكيبورد: مساعد تاني شغّال بالفعل على نفس السوكت، فمش هفتحها هنا.")
            except Exception as error:
                print(f"⚠️ اختصارات الكيبورد مش شغّالة: {error}")
            while True:
                print(f"\n👂 بانتظار كلمة التنبيه «{WAKE_WORDS[0]}»... (Ctrl+C للخروج)")
                robot_signal.send("waiting", f"مستنيك.. قول «{WAKE_WORDS[0]}»")
                try:
                    heard = listener.wait()
                except KeyboardInterrupt:
                    print("\n\nExiting Sound OS...")
                    return 0

                kind = listener.matched_kind
                cooldown = 0.0 if listener.key_triggered else command_cooldown(kind)  # الاختصار مقصود: مفيش صدى نتجاهله
                if cooldown and time.monotonic() - last_seen.get(kind, -1e9) < cooldown:
                    print(f"\n🔁 تجاهلت «{heard}» لأنها اتكررت بسرعة (أقل من {cooldown:g} ث من آخر مرة): غالباً صدى أو التقاط بالغلط")
                    listener.flush()
                    continue
                last_seen[kind] = time.monotonic()
                if kind.startswith("mode:"):
                    run_mic_mode(listener, kind[len("mode:"):])
                    continue
                if kind == "enroll_new":
                    print(f"\n🆕 سمعت «{wake_word.VOICE_COMMANDS['enroll_new']}»! ({heard}) — هسجّل الكلمات الناقصة بس")
                    gui_goto("enroll")  # الواجهة تنتقل لتبويب «تسجيل البصمة»
                    run_enroll_new_by_voice(listener)
                    continue
                if kind in ("up", "down"):
                    run_mic_step(listener, kind)
                    continue
                if kind == "gui":
                    print(f"\n🖥️ سمعت «{wake_word.VOICE_COMMANDS['gui']}»! ({heard})")  # بلا صفارة ولا صوت
                    if os.environ.get("SOUND_OS_FROM_GUI"):
                        print("ℹ️ الواجهة مفتوحة بالفعل (البرنامج شغّال من داخلها).")
                        continue
                    if open_gui_and_free_mic():
                        print("\n\nExiting Sound OS...")
                        return 0
                    continue
                if kind == "speech":
                    turn_on = not speak.is_enabled()
                    try:
                        speak.set_enabled(turn_on)
                    except OSError as error:
                        print(f"\n❌ تعذّر حفظ إعداد الشرح الصوتي: {error}")
                        beep("low")
                        continue
                    print(f"\n🗣️ سمعت «{wake_word.VOICE_COMMANDS['speech']}»! شرح الأمر بالصوت: {'شغّال' if turn_on else 'متوقف'}")
                    robot_signal.send("happy" if turn_on else "cancel", "صوتي شغّال: هتسمعني بعد كل صفارة" if turn_on else "تمام، هسكت", "" if turn_on else "الصفارات والكلام المكتوب زي ما هم")
                    beep("ok" if turn_on else "off")  # نغمتان صاعدتان = اشتغل، نغمتان هابطتان = وقف
                    listener.flush()
                    continue
                if kind == "level":
                    print(f"\n🎚️ سمعت «{wake_word.VOICE_COMMANDS['level']}»! ({heard})")
                    gui_goto("level")  # الواجهة تنتقل لتبويب «اختبار المايك»
                    beep()  # نفس صوت «ساوند»: يعرف المستخدم أن الأمر وصل، والفحص يبدأ بعد انتهاء الصوت
                    listener.flush()  # نرمي صدى الكلمة والصفارة حتى لا يدخلا في قياس ضوضاء الغرفة
                    run_level_check(voice, listener)
                    continue
                if kind == "enroll":
                    print(f"\n🆕 سمعت «{wake_word.VOICE_COMMANDS['enroll']}»! ({heard})")
                    gui_goto("enroll")  # الواجهة تنتقل لتبويب «تسجيل البصمة»
                    run_enroll_by_voice(listener)
                    continue

                print(f"\n✅ سمعتك! ({heard})")
                gui_goto("main")  # كلمة «ساوند»: الواجهة تنتقل لتبويب «تشغيل المشروع»
                announce("wake", "سمعتك!", "", "start")  # صوت ديف أو الصفارة الأصلية
                listener.flush()  # نبدأ الالتقاط من لحظة انتهاء الصوت، دون صدى الكلمة أو التنبيه

                print(f"🎙️ تكلم الآن... (أنتظر بدء كلامك {wake_word.COMMAND_START_TIMEOUT:g} ث، ويتوقف عند انتهاء جملتك)")
                robot_signal.send("listening", "اتفضل، بسمعك...", f"هستنى لحد {wake_word.COMMAND_START_TIMEOUT:g} ثواني تبدأ كلامك")
                try:
                    audio, status = listener.capture_command()
                except KeyboardInterrupt:
                    print("\nتم إلغاء التسجيل.")
                    announce("cancel", "تمام، ألغيت", "", "cancel")  # ثلاث نغمات هابطة (أو صوت ديف): أُلغي التسجيل قبل Whisper
                    listener.flush()
                    continue
                if status == "cancelled":
                    print("\n🚫 تم الإلغاء.")
                    announce("cancel", "تمام، ألغيت الأمر", "ما اتبعتش لأي حاجة", "cancel")  # ثلاث نغمات هابطة (أو صوت ديف): أُلغي التسجيل قبل Whisper
                    listener.flush()  # نرمي صدى الصوت حتى لا يلتقطه المايك
                    continue
                if status == "timeout":
                    print("\nلم أسمع أمراً.")
                    announce("confused", "ما سمعتش أمر", "قول «ساوند» وجرّب تاني")
                    listener.flush()
                    continue

                robot_signal.send("thinking", "بفهم كلامك...")
                user_text = record_command(voice, audio=audio)
                if user_text is None:
                    announce("oops", "حصلت مشكلة في تسجيل الصوت", "بص على السجل")
                    listener.flush()
                    continue
                if not user_text:
                    print("\nلم أفهم الصوت، حاول مرة أخرى.")
                    announce("confused", "ما فهمتش الصوت", "جرّب تاني بصوت أوضح")
                    listener.flush()
                    continue
                print(f"\n🗣️ سمعتُ: {user_text}")
                handle(user_text)
                listener.flush()  # نرمي ما التقطه المايك أثناء الشرح الصوتي حتى لا يُحسب كلاماً
    except KeyboardInterrupt:
        print("\n\nتم الإلغاء.")
        return 1
    except Exception as error:
        print(f"\nError (mic): {type(error).__name__}: {error}")
        return 1


def input_loop(voice) -> int:
    """وضع --enter (صوت بزر Enter + كتابة) أو --text (كتابة فقط، voice = None)."""
    while True:
        try:
            if voice:
                user_text = input("\n🎙️ اضغط Enter لتتكلم، أو اكتب الأمر نصاً (exit للخروج): ").strip()
            else:
                user_text = input("\nEnter command: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n\nExiting Sound OS...")
            return 0

        # Stop the loop
        if user_text.lower() in {"exit", "quit"}:
            print("\nExiting Sound OS...")
            return 0

        # Enter فقط: نسمع من المايك (وفي وضع --text نتجاهل الإدخال الفارغ)
        if not user_text:
            if voice is None:
                print("Please enter a command.")
                continue
            user_text = record_command(voice)
            if user_text is None:
                continue
            if not user_text:
                print("\nلم أفهم الصوت، حاول مرة أخرى.")
                continue
            print(f"\n🗣️ سمعتُ: {user_text}")

        handle(user_text)


def enroll_mode() -> int:
    """python main.py --enroll: يسجّل بصمة كلمة التنبيه فقط (لا يحمّل Whisper ولا Qwen)."""
    import wake_word

    try:
        with wake_word.WakeListener(None, read_mic_index()) as listener:
            wake_word.enroll(listener)
    except KeyboardInterrupt:
        print("\n\nتم الإلغاء: بصمتك المحفوظة (لو موجودة) زي ما هي ولم تتغيّر.")
        return 1
    except Exception as error:
        print(f"\nError: {error}")
        return 1
    print("\nجاهز: شغّل  python main.py")
    return 0


def enroll_modes_mode() -> int:
    """python main.py --enroll-modes: يسجّل الكلمات الصوتية الناقصة فقط (أسماء أوضاع المايك الجديدة، كلمة «واجهة») ويدمجها في البصمة (لا يحمّل Whisper ولا Qwen)."""
    import wake_word

    try:
        with wake_word.WakeListener(None, read_mic_index()) as listener:
            wake_word.enroll_modes(listener)
    except KeyboardInterrupt:
        print("\n\nتم الإلغاء: بصمتك المحفوظة (لو موجودة) زي ما هي ولم تتغيّر.")
        return 1
    except Exception as error:
        print(f"\nError: {error}")
        return 1
    print("\nجاهز: قل اسم الوضع وأنت بانتظار «ساوند» (python main.py)")
    return 0


def main(argv=None) -> int:
    global DRY_RUN
    argv = sys.argv[1:] if argv is None else argv
    DRY_RUN = "--dry" in argv
    mode = ("enroll-modes" if "--enroll-modes" in argv else "enroll" if "--enroll" in argv else "text" if "--text" in argv
            else "enter" if "--enter" in argv else "wake")

    print("=" * 50)
    print(f"Sound Operating System  {VERSION}")
    print("Type 'exit' or 'quit' to stop" if mode in ("text", "enter") else "Press Ctrl+C to stop")
    if DRY_RUN:
        print("Dry run: commands are generated and validated, never executed")
    print("=" * 50)

    if mode == "enroll-modes":
        return enroll_modes_mode()
    if mode == "enroll":
        return enroll_mode()

    # 1) نتأكد أن Ollama يعمل وأن الموديل موجود قبل تحميل أي شيء، لنفشل بسرعة برسالة واضحة
    try:
        check_llm()
    except LLMError as error:
        print(f"\n❌ {error}")
        return 1

    # 2) نحمّل الصوت (وكاشف كلمة التنبيه) قبل أن نبدأ الاستماع
    voice = None if mode == "text" else load_voice()
    detector, cancel_detector = make_detector(voice) if mode == "wake" else (None, None)

    # 3) نجهّز Qwen مرة واحدة حتى تكون الأوامر التالية سريعة
    try:
        warm_up()
    except LLMError as error:
        print(f"\n❌ {error}")
        return 1

    print("\n✅ النماذج جاهزة.")
    if mode == "wake":
        return wake_loop(voice, detector, cancel_detector)
    return input_loop(voice)


if __name__ == "__main__":
    sys.exit(main())
