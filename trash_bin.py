"""trash_bin.py: سلة محذوفات لأوامر الحذف الصوتية، عشان «استرجع» يرجّع آخر حاجة اتمسحت.

  rm / rmdir (عن طريق terminal.py) ما بيمسحوش نهائياً: بينقلوا الملف أو الفولدر (بمحتوياته) لسلة،
  وأمر `restore` («استرجع آخر ملف اتمسح») بيرجّع آخر واحد لمكانه الأصلي. كل «استرجع» بيرجّع واحد (الأحدث أولاً).

  السلة: ~/.local/share/sound_os/trash  (أو $XDG_DATA_HOME/sound_os/trash)
  بنحتفظ بآخر TRASH_MAX_ITEMS عنصر؛ الأقدم منهم بيتمسح نهائياً لما العدد يزيد.
  استرجاع حاجة مكانها الأصلي مشغول: ما بنكتبش فوق حاجة، بيرجع باسم جديد (_restored).
"""
import json
import os
import shutil
import time
import uuid

TRASH_ENABLED = True    # False = الحذف نهائي زي الأول (rm / rmdir العاديين)
TRASH_MAX_ITEMS = 20    # آخر كام عنصر نحتفظ بيهم

LAST_RESTORED = {}      # (name, is_dir, renamed) لآخر استرجاع ناجح: speak.describe بيقراه عشان ديف يقول اسم الملف
LAST_MESSAGE = ""       # آخر رسالة (نجاح أو فشل)


def trash_dir() -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "sound_os", "trash")


def _index_path() -> str:
    return os.path.join(trash_dir(), "index.json")


def _load() -> list:
    try:
        with open(_index_path(), encoding="utf-8") as f:
            data = json.load(f)
        return [e for e in data if isinstance(e, dict) and e.get("id") and e.get("original")] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []  # ملف الفهرس مش موجود أو بايظ: نبدأ من فاضي (العناصر نفسها فاضلة في فولدرها)


def _save(entries: list) -> None:
    os.makedirs(trash_dir(), exist_ok=True)
    tmp = _index_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _index_path())  # كتابة ذرّية: ما نسيبش فهرس نصف مكتوب


def move_to_trash(path: str) -> dict:
    """ينقل ملف/فولدر (بمحتوياته) للسلة ويسجّله. يرفع OSError لو فشل، وساعتها ما اتمسحش حاجة."""
    source = os.path.abspath(path.rstrip("/") or path)
    if not os.path.lexists(source):
        raise FileNotFoundError(source)
    item_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    slot = os.path.join(trash_dir(), item_id)
    os.makedirs(slot)
    name = os.path.basename(source)
    try:
        shutil.move(source, os.path.join(slot, name))
    except OSError:
        shutil.rmtree(slot, ignore_errors=True)
        raise
    is_dir = os.path.isdir(os.path.join(slot, name)) and not os.path.islink(os.path.join(slot, name))
    entries = _load()
    entries.append({"id": item_id, "name": name, "original": source, "is_dir": is_dir, "deleted_at": int(time.time())})
    while len(entries) > TRASH_MAX_ITEMS:  # الأقدم يتمسح نهائياً
        old = entries.pop(0)
        shutil.rmtree(os.path.join(trash_dir(), old["id"]), ignore_errors=True)
    _save(entries)
    return entries[-1]


def _free_name(path: str) -> str:
    """لو المكان الأصلي مشغول: path_restored ثم path_restored2 ..."""
    if not os.path.lexists(path):
        return path
    stem, ext = os.path.splitext(path)
    for n in range(1, 1000):
        candidate = f"{stem}_restored{'' if n == 1 else n}{ext}"
        if not os.path.lexists(candidate):
            return candidate
    raise FileExistsError(path)


def restore_last():
    """يرجّع آخر عنصر اتمسح لمكانه الأصلي. يرجع (نجح؟، رسالة). العنصر ما بيتشالش من السلة إلا لو الرجوع نجح."""
    global LAST_MESSAGE
    entries = _load()
    while entries:
        entry = entries[-1]
        stored = os.path.join(trash_dir(), entry["id"], entry["name"])
        if not os.path.lexists(stored):  # اتمسح من السلة بإيد حد: نشيله من الفهرس ونجرّب اللي قبله
            entries.pop()
            _save(entries)
            continue
        target = _free_name(entry["original"])
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.move(stored, target)
        except OSError as error:
            LAST_MESSAGE = f"ما قدرتش أرجّع «{entry['name']}»: {error}"
            return False, LAST_MESSAGE
        entries.pop()
        _save(entries)
        shutil.rmtree(os.path.join(trash_dir(), entry["id"]), ignore_errors=True)
        renamed = target != entry["original"]
        LAST_RESTORED.clear()
        LAST_RESTORED.update(name=os.path.basename(target), is_dir=entry["is_dir"], renamed=renamed)
        kind = "الفولدر" if entry["is_dir"] else "الملف"
        LAST_MESSAGE = f"↩️ رجّعت {kind} «{os.path.basename(target)}» في {os.path.dirname(target)}" + (
            " (باسم جديد لأن الاسم الأصلي مشغول)" if renamed else "")
        return True, LAST_MESSAGE
    LAST_MESSAGE = "مفيش حاجة اتمسحت أسترجعها."
    return False, LAST_MESSAGE
