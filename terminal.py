"""terminal.py: تنفيذ أمر Bash (أو أكتر من أمر) بعد أن يعتمده validator.py.

    from terminal import Terminal
    Terminal('ls -la')                              # يرجع كود الخروج (0 = نجح)
    Terminal('mkdir "A"\\ntouch "A/b.txt"')          # أكتر من أمر: سطر لكل أمر (أو && بينهم)

ماذا يفعل:
  1) أوامر الحذف (rm / rmdir / unlink / shred / find -delete) تطلب تأكيد y/n قبل التنفيذ.
  2) ينفّذ بدون shell (shlex.split + shell=False): ينفَّذ بالضبط ما اعتمده validator،
     فلا يستطيع & أو $VAR أو * أن يغيّر معنى الأمر بعد التحقق.
  3) برامج الواجهة (المتصفحات و xdg-open) تُشغَّل في الخلفية ولا ننتظرها، وإلا يتجمّد
     المساعد حتى تغلق المتصفح (subprocess.call ينتظر انتهاء البرنامج).
  4) لو الطلب فيه أكتر من أمر: ينفّذهم بالترتيب، ويقف عند أول أمر يفشل (زي &&).
"""
import os
import re
import shlex
import subprocess
from pathlib import Path
import trash_bin
from validator import split_commands

DELETE_COMMANDS = {"rm", "rmdir", "unlink", "shred"}

# برامج رسومية: تبقى شغّالة بعد الأمر، فنطلقها في الخلفية ونرجع فوراً
GUI_COMMANDS = {"firefox", "google-chrome", "chromium", "xdg-open"}


def _gui_env():
    """بيئة تشغيل برامج الواجهة. لو البرنامج بدأ تلقائياً مع النظام قد لا يملك DISPLAY، فنأخذها من جلسة systemd."""
    env = os.environ.copy()
    if "DISPLAY" in env or "WAYLAND_DISPLAY" in env:
        return env
    try:
        out = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=3).stdout
        for line in out.splitlines():
            key, _, value = line.partition("=")
            if value and key in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_CURRENT_DESKTOP"):
                env[key] = value
    except Exception:
        pass
    return env

SINK = "@DEFAULT_AUDIO_SINK@"
MIN_BRIGHTNESS = 5  # الأوامر الصوتية لا تنزل بالسطوع تحت هذا الرقم (شاشة سوداء = ما تقدرش تشوف حاجة)


def _capture(args):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def report_after(args):
    """بعد أوامر الصوت والسطوع: يطبع الحالة الفعلية، ويرفع السطوع للحد الأدنى لو نزل تحته."""
    name = os.path.basename(args[0])
    if name == "wpctl" and len(args) > 1 and args[1] in ("set-volume", "set-mute"):
        out = _capture(["wpctl", "get-volume", SINK])
        match = re.search(r"Volume:\s*([0-9.]+)", out)
        if match:
            percent = round(float(match.group(1)) * 100)
            print(f"🔇 الصوت مكتوم ({percent}%)" if "[MUTED]" in out else f"🔊 مستوى الصوت {percent}%")
    elif name == "brightnessctl":
        info = _capture(["brightnessctl", "-m"]).strip().split(",")  # الجهاز,الفئة,الحالي,النسبة%,الأقصى
        match = re.fullmatch(r"(\d+)%", info[3]) if len(info) >= 4 else None
        if match:
            percent = int(match.group(1))
            if percent < MIN_BRIGHTNESS:
                _capture(["brightnessctl", "set", f"{MIN_BRIGHTNESS}%"])
                print(f"🔆 رفعت السطوع للحد الأدنى {MIN_BRIGHTNESS}% (حتى لا تصير الشاشة سوداء)")
            else:
                print(f"🔆 السطوع {percent}%")


YES_ANSWERS = ("y", "yes", "اه", "أه", "ايوه", "أيوه", "نعم")  # أي إجابة غيرها (أو Enter) = إلغاء


def is_delete_command(bash_script):
    """True لو أي جزء من السكربت يحذف ملفات (يفصل على && || ; | وعلى الأسطر، ويتجاوز sudo)."""
    parts = re.split(r"&&|\|\||;|\||\n", bash_script)
    for part in parts:
        tokens = part.strip().split()
        while tokens and tokens[0] == "sudo":
            tokens = tokens[1:]
        if not tokens:
            continue
        name = os.path.basename(tokens[0])  # /bin/rm  ←  rm
        if name in DELETE_COMMANDS:
            return True
        if name == "find" and "-delete" in tokens:
            return True
    return False


def _prepare_transfer(args):
    """قبل cp / mv: يتأكد إن المصدر موجود، وإن النسخ لملف (مش فولدر)، وإن الوجهة (أو الملف جوّا الفولدر الوجهة) مش موجودة، فلا نكتب فوق حاجة أبداً.
    يرجع قائمة الأمر نفسها، أو None لو اتمنع."""
    name = os.path.basename(args[0])
    source, destination = args[1], args[2]
    if not os.path.lexists(source):
        print(f"❌ «{source}» مش موجود في المجلد: {os.getcwd()}")
        return None
    if name == "cp" and os.path.isdir(source):
        print("ℹ️ نسخ الفولدرات مش مدعوم، النسخ للملفات بس.")
        return None
    final = os.path.join(destination, os.path.basename(source.rstrip("/"))) if os.path.isdir(destination) else destination
    if os.path.lexists(final):
        print(f"❌ «{final}» موجود بالفعل، ما بكتبش فوقه (اختار اسم تاني أو احذفه الأول).")
        return None
    return args


def _delete_to_trash(name, target):
    """rm / rmdir بتنقل للسلة بدل المسح النهائي (trash_bin.py)، فـ«استرجع» ترجّعها. نفس شروط rm / rmdir الأصلية.
    يرجع كود الخروج."""
    if not os.path.lexists(target):
        print(f"❌ «{target}» مش موجود في المجلد: {os.getcwd()}")
        return 1
    is_dir = os.path.isdir(target) and not os.path.islink(target)
    if name == "rm" and is_dir:
        print(f"❌ «{target}» فولدر، مش ملف (احذف الفولدر بأمر مسح فولدر لو فاضي).")
        return 1
    if name == "rmdir":
        if not is_dir:
            print(f"❌ «{target}» مش فولدر.")
            return 1
        if os.listdir(target):
            print(f"❌ الفولدر «{target}» مش فاضي، ما بمسحش فولدر فيه حاجات.")
            return 1
    try:
        trash_bin.move_to_trash(target)
    except OSError as error:  # ما نمسحش نهائي لو السلة فشلت: الأمان أهم
        print(f"❌ ما قدرتش أنقله لسلة المحذوفات ({error})، فما مسحتش حاجة.")
        return 1
    print("✅ تم التنفيذ")
    print("🗑️ اتنقل لسلة المحذوفات. لو مسحته بالغلط قول «استرجع».")
    return 0


def run_single(command):
    """ينفّذ أمراً واحداً ويرجع كود الخروج: 0 نجح، 1 أمر غير صالح، 127 البرنامج غير مثبّت."""
    try:
        args = shlex.split(command)
    except ValueError as error:  # مثلاً علامة اقتباس ناقصة
        print(f"❌ الأمر غير صالح: {error}")
        return 1
    if not args:
        return 1

    name = os.path.basename(args[0])
    try:
        if name in GUI_COMMANDS:
            subprocess.Popen(
                args,
                env=_gui_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,  # يبقى شغّالاً حتى لو أغلقت المساعد أو ضغطت Ctrl+C
            )
            print(f"🚀 تم تشغيل: {name}")
            return 0
        if name == "restore" and len(args) == 1:
            ok, message = trash_bin.restore_last()
            print(message if ok else f"❌ {message}")
            if ok:
                print("✅ تم التنفيذ")
            return 0 if ok else 1
        if name in ("rm", "rmdir") and len(args) == 2 and trash_bin.TRASH_ENABLED:
            return _delete_to_trash(name, args[1])
        if name in ("cp", "mv") and len(args) == 3:
            args = _prepare_transfer(args)
            if args is None:
                return 1
        if name == "mkdir" and not any(a.startswith("-") for a in args[1:]):
            targets = args[1:]
            if targets and all(os.path.isdir(t) for t in targets):
                print(f"ℹ️ الفولدر موجود بالفعل: {' '.join(targets)}")
                return 0
        code = subprocess.call(args, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        print(f"❌ البرنامج غير مثبّت: {args[0]}")
        return 127

    if code == 0:
        print("✅ تم التنفيذ")
        report_after(args)
    elif name == "pkill" and code == 1:
        print(f"ℹ️ مفيش برنامج شغّال بالاسم ده: {' '.join(args[1:])}")
    else:
        print(f"❌ فشل التنفيذ (كود الخروج {code})")
    return code


def Terminal(bash_script):
    """ينفّذ الأمر (أو الأوامر بالترتيب) ويرجع كود الخروج: 0 نجح، 1 إلغاء أو أمر غير صالح، 127 البرنامج غير مثبّت.
    مع أكتر من أمر: يقف عند أول فشل ويرجع كوده، ولا ينفّذ الباقي."""
    commands = split_commands(bash_script)
    if not commands or any(not command for command in commands):
        return 1

    if is_delete_command(bash_script):
        shown = "\n".join(f"  {command}" for command in commands)
        try:
            try:
                import robot_signal
                robot_signal.send("ask", "الأمر ده هيحذف ملفات، متأكد؟", "اختار «نعم، احذف» أو «لا، إلغاء»")
            except Exception:
                pass
            answer = input(f"⚠️ الأمر ده هيحذف ملفات:\n{shown}\n  (في المجلد: {os.getcwd()})\nمتأكد؟ (y/n): ").strip().lower()
        except (EOFError, KeyboardInterrupt):  # مفيش كيبورد/تيرمنال متاح: نعتبرها "لا"
            answer = ""
        if answer not in YES_ANSWERS:
            print("تم الإلغاء ❌")
            return 1

    code = 0
    for number, command in enumerate(commands, 1):
        if len(commands) > 1:
            print(f"▶️ ({number}/{len(commands)}) {command}")
        code = run_single(command)
        if code != 0:
            left = len(commands) - number
            if left:
                print(f"⛔ وقفت هنا، ومتنفّذش باقي الأوامر ({left})")
            return code
    return code

def execute_project_write(data: dict) -> tuple[int, str]:
    project_dir = (Path.home() / "SoundOS_Projects" / data["project_name"]).resolve()
    project_dir.mkdir(parents=True, exist_ok=True)

    for f in data["files"]:
        target = (project_dir / f["path"]).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(f.get("content", "")), encoding="utf-8")

    open_file = data.get("open_file")
    if open_file:
        target_open = (project_dir / open_file).resolve()
        if project_dir in target_open.parents and target_open.exists():
            run_single(f'xdg-open "{target_open}"')

    return 0, str(project_dir)
    
