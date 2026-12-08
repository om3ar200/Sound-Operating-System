import ipaddress
import re
import shlex
from urllib.parse import urlparse

ALLOWED_COMMANDS = {
    "firefox",
    "google-chrome",
    "chromium",
    "xdg-open",
    "mkdir",
    "touch",
    "rm",
    "rmdir",
    "cp",
    "mv",
    "restore",
    "ls",
    "pwd",
    "uname",
    "pkill",
    "wpctl",
    "brightnessctl",
    "loginctl",
}


ALLOWED_APPS = {
    "firefox",
    "google-chrome",
    "chromium",
}


ALLOWED_WEBSITES = {
    "youtube.com",
    "www.youtube.com",
    "facebook.com",
    "www.facebook.com",
    "google.com",
    "www.google.com",
}


DANGEROUS_PATHS = {
    "/",
    "/etc",
    "/root",
    "/bin",
    "/boot",
    "/dev",
    "/home",
    "/lib",
    "/opt",
    "/proc",
    "/sys",
    "/tmp",
    "/usr",
    "/var",
}


FORBIDDEN_OPERATORS = {
    ";",
    "&&",
    "||",
    "|",
    ">",
    ">>",
    "<",
    "$(",
    "`",
}

# أقصى عدد أوامر في طلب واحد (مثلاً: فولدر + ملف جواه).
MAX_COMMANDS = 3


def _split_and(line: str) -> list[str]:
    """يقسّم سطراً على && الموجودة خارج علامات الاقتباس فقط (&& داخل "..." تبقى جزءاً من الاسم وتُرفض لاحقاً)."""
    parts, current, quote, i = [], [], None, 0

    while i < len(line):
        ch = line[i]

        if quote:
            current.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < len(line):
                i += 1
                current.append(line[i])
            elif ch == quote:
                quote = None
        elif ch == "\\" and i + 1 < len(line):
            current.append(ch)
            i += 1
            current.append(line[i])
        elif ch in "\"'":
            quote = ch
            current.append(ch)
        elif line.startswith("&&", i):
            parts.append("".join(current).strip())
            current = []
            i += 1  # نتخطى & الثانية
        else:
            current.append(ch)

        i += 1

    parts.append("".join(current).strip())
    return parts


def split_commands(script: str) -> list[str]:
    """يقسّم الطلب إلى أوامر منفصلة: كل سطر أمر، وتُعامل && (خارج الاقتباس) كفاصل أيضاً.
    لا يُستخدم shell أبداً: كل أمر يُتحقق منه وينفَّذ لوحده (انظر terminal.py)."""
    commands = []

    for line in (script or "").splitlines():
        if line.strip():
            commands.extend(_split_and(line.strip()))

    return commands


def validate_path(path: str) -> bool:
    if not path:
        return False

    if path.startswith("/"):
        return False

    if path.startswith("~"):
        return False

    if ".." in path:
        return False

    if path in DANGEROUS_PATHS:
        return False

    return True


def validate_mkdir(parts: list[str]) -> bool:
    if len(parts) != 2:
        return False

    return validate_path(parts[1])


def validate_touch(parts: list[str]) -> bool:
    if len(parts) != 2:
        return False

    return validate_path(parts[1])


# ───────── الحذف: rm (ملف) و rmdir (فولدر فاضي) ─────────
# يُسمح فقط بحروف (عربي/إنجليزي) وأرقام ومسافة و . _ - + , ( ) @ = % و / للمجلدات الفرعية.
# أي رمز خاص بالـshell ($ & * ? [ ] { } \ ! # ~ ' " ; | < > `) مرفوض في الحذف تحديداً.
SAFE_DELETE_PATH = re.compile(r"[\w .,+()@=%/-]+")


def validate_delete_path(path: str) -> bool:
    """مسار واحد نسبي واضح الاسم: ليس مطلقاً ولا فيه .. أو ~ (من validate_path)، بدون رموز shell،
    لا يبدأ بـ - (حتى لا يُقرأ كخيار)، وبدون ملفات أو فولدرات مخفية (تبدأ بنقطة)."""
    if not validate_path(path):
        return False

    if path != path.strip() or path.startswith("-"):
        return False

    if not SAFE_DELETE_PATH.fullmatch(path):
        return False

    for part in path.rstrip("/").split("/"):
        if not part.strip() or part.startswith("."):
            return False

    return True


def validate_delete(parts: list[str]) -> bool:
    # rm "ملف" أو rmdir "فولدر" فقط: مسار واحد، بدون أي خيارات (-r / -f / -rf)
    if len(parts) != 2:
        return False

    return validate_delete_path(parts[1])


# ───────── النسخ والنقل/إعادة التسمية: cp و mv ─────────
# مصدر واحد ووجهة واحدة، نفس قيود مسار الحذف (نسبي، بدون رموز shell، بدون مخفي، بدون .. أو ~)، وبدون أي خيارات.
# cp للملفات فقط (بدون -r)، والتنفيذ (terminal.py) يرفض الكتابة فوق وجهة موجودة، فلا شيء يضيع.
def validate_transfer(parts: list[str]) -> bool:
    if len(parts) != 3:
        return False

    source, destination = parts[1], parts[2]

    if not validate_delete_path(source) or not validate_delete_path(destination):
        return False

    return source.rstrip("/") != destination.rstrip("/")


def validate_url(url: str) -> bool:
    parsed = urlparse(url)

    # Only HTTPS websites are allowed
    if parsed.scheme != "https":
        return False

    # Must have a hostname
    if not parsed.hostname:
        return False

    # Reject credentials inside URLs
    if parsed.username or parsed.password:
        return False

    hostname = parsed.hostname.lower()

    # Reject local/internal destinations
    forbidden_hosts = {
        "localhost",
        "127.0.0.1",
        "::1",
        "0.0.0.0",
    }

    if hostname in forbidden_hosts:
        return False

    # Reject IP addresses
    try:
        ipaddress.ip_address(hostname)
        return False
    except ValueError:
        pass

    # Domain must contain a dot
    if "." not in hostname:
        return False

    return True

def validate_browser(parts: list[str]) -> bool:
    if len(parts) == 1:
        return True

    if len(parts) != 2:
        return False

    return validate_url(parts[1])


def validate_xdg_open(parts: list[str]) -> bool:
    if len(parts) != 2:
        return False

    return validate_url(parts[1])


def validate_pkill(parts: list[str]) -> bool:
    if len(parts) != 2:
        return False

    return parts[1] in ALLOWED_APPS


def validate_ls(parts: list[str]) -> bool:
    return parts in [
        ["ls"],
        ["ls", "-la"],
    ]


def validate_pwd(parts: list[str]) -> bool:
    return parts == ["pwd"]


def validate_uname(parts: list[str]) -> bool:
    return parts == ["uname", "-a"]


# ───────── أوامر النظام: صوت السماعات والكتم (wpctl) والسطوع (brightnessctl) وقفل الشاشة (loginctl) ─────────
SINK = "@DEFAULT_AUDIO_SINK@"  # السماعات فقط. المايك (@DEFAULT_AUDIO_SOURCE@) ممنوع: كتمه بالصوت يُسكت المساعد نفسه


def _percent(value: str, low: int, high: int, suffix: str = "") -> bool:
    """«40%» (suffix فاضي) أو «10%+» / «10%-»: عدد صحيح بين low و high."""
    match = re.fullmatch(r"(\d{1,3})%" + re.escape(suffix), value)
    return bool(match) and low <= int(match.group(1)) <= high


def validate_wpctl(parts: list[str]) -> bool:
    if parts == ["wpctl", "get-volume", SINK]:
        return True

    # wpctl set-mute SINK 1|0|toggle
    if len(parts) == 4 and parts[1] == "set-mute":
        return parts[2] == SINK and parts[3] in ("0", "1", "toggle")

    # wpctl set-volume [-l 1.0] SINK N% | N%+ | N%-   (الزيادة النسبية تلزمها -l 1.0 حتى لا يتجاوز الصوت 100%)
    if len(parts) >= 2 and parts[1] == "set-volume":
        rest = parts[2:]
        limited = rest[:2] in (["-l", "1"], ["-l", "1.0"])
        if limited:
            rest = rest[2:]
        if len(rest) != 2 or rest[0] != SINK:
            return False
        value = rest[1]
        return _percent(value, 0, 100) or _percent(value, 1, 30, "-") or (limited and _percent(value, 1, 30, "+"))

    return False


def validate_brightnessctl(parts: list[str]) -> bool:
    # brightnessctl set N% (5..100) | N%+ | N%- (1..30)؛ Terminal يرفع السطوع للحد الأدنى لو نزل تحت 5%
    if len(parts) != 3 or parts[1] != "set":
        return False

    value = parts[2]
    return _percent(value, 5, 100) or _percent(value, 1, 30, "+") or _percent(value, 1, 30, "-")


def validate_loginctl(parts: list[str]) -> bool:
    return parts == ["loginctl", "lock-session"]


def validate_single(command: str) -> bool:
    """فحص أمر واحد (نفس الفحوص القديمة بدون أي تخفيف)."""

    if not command:
        return False

    if command.strip() == "UNSUPPORTED":
        return False

    # Block shell operators
    for operator in FORBIDDEN_OPERATORS:
        if operator in command:
            return False

    try:
        parts = shlex.split(command)
    except ValueError:
        return False

    if not parts:
        return False

    executable = parts[0]

    # Command must be explicitly allowed
    if executable not in ALLOWED_COMMANDS:
        return False

    # Application commands
    if executable in ALLOWED_APPS:
        return validate_browser(parts)

    # Close application
    if executable == "pkill":
        return validate_pkill(parts)

    # Create folder
    if executable == "mkdir":
        return validate_mkdir(parts)

    # Create file
    if executable == "touch":
        return validate_touch(parts)

    # Open website
    if executable == "xdg-open":
        return validate_xdg_open(parts)

    # List files
    if executable == "ls":
        return validate_ls(parts)

    # Current directory
    if executable == "pwd":
        return validate_pwd(parts)

    # System information
    if executable == "uname":
        return validate_uname(parts)

    # Delete a file (rm) or an empty folder (rmdir): Terminal asks y/n before running
    if executable in ("rm", "rmdir"):
        return validate_delete(parts)

    # Undo the last delete (restore): no arguments at all
    if executable == "restore":
        return len(parts) == 1

    # Copy a file (cp) or move/rename (mv): one source, one destination, never overwrites (see terminal.py)
    if executable in ("cp", "mv"):
        return validate_transfer(parts)

    # Speaker volume / mute
    if executable == "wpctl":
        return validate_wpctl(parts)

    # Screen brightness
    if executable == "brightnessctl":
        return validate_brightnessctl(parts)

    # Lock the screen
    if executable == "loginctl":
        return validate_loginctl(parts)

    return False


def validate_bash(command: str) -> bool:
    """يقبل أمراً واحداً، أو حتى MAX_COMMANDS أوامر (سطر لكل أمر، أو مفصولة بـ &&).
    كل أمر يمر على كل الفحوص لوحده، ولا يُسمح بأكثر من أمر حذف واحد في الطلب."""
    commands = split_commands(command)

    if not commands or len(commands) > MAX_COMMANDS:
        return False

    deletes = transfers = restores = 0

    for single in commands:
        if not validate_single(single):
            return False

        name = shlex.split(single)[0]
        if name in ("rm", "rmdir"):
            deletes += 1
        elif name in ("cp", "mv"):
            transfers += 1
        elif name == "restore":
            restores += 1

    return deletes <= 1 and transfers <= 1 and restores <= 1 and not (restores and deletes)  # «استرجع» لوحده: مع rm يرجّع اللي لسه ماسحه

from pathlib import Path

SAFE_PROJECTS_ROOT = (Path.home() / "SoundOS_Projects").resolve()
ALLOWED_CODE_EXTS = {".html", ".css", ".js", ".py", ".json", ".md", ".txt"}

def validate_project_payload(data: dict) -> tuple[bool, str]:
    project_name = data.get("project_name", "").strip()
    files = data.get("files", [])
    if not project_name or "/" in project_name or ".." in project_name:
        return False, "اسم المشروع غير صالح"
    if not files or len(files) > 10:
        return False, "عدد الملفات غير مسموح"

    project_dir = (SAFE_PROJECTS_ROOT / project_name).resolve()
    if SAFE_PROJECTS_ROOT not in project_dir.parents:
        return False, "مسار المشروع خارج المجلد الآمن"

    for f in files:
        rel = Path(f.get("path", ""))
        if rel.is_absolute() or ".." in rel.parts or rel.suffix.lower() not in ALLOWED_CODE_EXTS:
            return False, f"ملف أو امتداد غير مسموح: {rel}"
    return True, "ok"
