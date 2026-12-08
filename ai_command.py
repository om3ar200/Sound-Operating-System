"""وحدة الذكاء الاصطناعي: تحويل النص (من الصوت أو الكتابة) إلى أمر Bash.

كانت تعتمد على Groq (إنترنت + مفتاح API). هذه النسخة تعمل محلياً بالكامل عبر Ollama بموديل Qwen 2.5 3B.
الواجهة لم تتغير: generate_bash(user_text) ترجع أمر Bash أو UNSUPPORTED، ويبقى التحقق من الأمر
على عاتق validator.validate_bash.
"""
import json
import os
import re
import shlex
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlparse

from command_spec import (
    SUPPORTED_COMMANDS,
    SUPPORTED_APPLICATIONS,
    SUPPORTED_WEBSITES,
    SUPPORTED_SEARCH_ENGINES,
)
from validator import ALLOWED_APPS, ALLOWED_COMMANDS, MAX_COMMANDS, validate_bash

# ───────────────────────── الإعدادات ─────────────────────────
# عنوان خادم Ollama (يُقرأ من المتغير OLLAMA_HOST إن وُجد)
OLLAMA_URL = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")

# اسم الموديل كما يظهر في الأمر:  ollama list
LLM_MODEL = "qwen2.5:3b"

# "compact": برومبت مختصر + أمثلة (أسرع بكثير وأنسب لموديل 3B على المعالج)
# "full"   : البرومبت الأصلي الطويل للفريق (موجود أدناه، مع إضافة قسمي الحذف)
PROMPT_MODE = "compact"

KEEP_ALIVE = "1h"       # يُبقي الموديل في الذاكرة بين الأوامر حتى لا يُعاد تحميله
MAX_NEW_TOKENS = 128    # الأمر قصير (حتى 3 أوامر)، وهذا يمنع الإطالة
LLM_TIMEOUT = 300       # بالثواني: أول طلب قد يحتاج وقتاً (تحميل الموديل وقراءة البرومبت)
SHOW_LLM_STATS = True   # يطبع زمن كل طلب وعدد التوكنات (مفيد لقياس السرعة)

# ذاكرة السياق: كل أمر يفتكر آخر متصفح وآخر موقع فتحتهم (افتح كروم ← افتح يوتيوب ← ابحث عن X يكمّلوا في كروم ويوتيوب)
CONTEXT_ENABLED = True

# «افتح أول فيديو / أول نتيجة»: نحوّل البحث لرابط بيروّح لأول نتيجة بدل صفحة النتايج.
# جوجل (btnI) بقى يعرض صفحة «Redirect Notice» لازم تدوس فيها، فبنستخدم DuckDuckGo: «\\» في أول البحث = اذهب لأول نتيجة.
# لو الرابط ده وقف يشتغل غيّره هنا ({q} = كلمات البحث مفصولة بـ +).
FIRST_RESULT_ENABLED = True
FIRST_RESULT_URL = "https://duckduckgo.com/?q=%5C{q}"
CONTEXT_SECONDS = 600   # بعد المدة دي من غير أوامر متصفح، السياق بيتنسي (10 دقايق)


# ═════════ البرومبت الأصلي للفريق (مع إضافة قسمي DELETE FILE / DELETE FOLDER) — يُستخدم عند PROMPT_MODE = "full" ═════════

def build_system_prompt() -> str:

    applications = ", ".join(sorted(SUPPORTED_APPLICATIONS))
    websites = ", ".join(sorted(SUPPORTED_WEBSITES))
    search_engines = ", ".join(sorted(SUPPORTED_SEARCH_ENGINES))
    commands = ", ".join(sorted(SUPPORTED_COMMANDS))

    return f"""
You are the AI command generation module of a Linux voice-controlled operating system.

Your job:
Convert the user's natural language request into ONE safe Bash command.

The user may speak in Arabic or English.

SYSTEM CAPABILITIES

Supported operations:
{commands}

Supported applications:
{applications}

Supported websites:
{websites}

Supported search targets:
{search_engines}


APPLICATION OPENING

If the user asks to open a supported application,
generate the corresponding executable.

Examples:

Open Firefox
→ firefox

افتح فايرفوكس
→ firefox

Open Chrome
→ google-chrome


WEBSITE OPENING

The user may ask to open any public website, not only the
websites listed in SUPPORTED_WEBSITES.

If the user asks to open a website:

1. Understand the website name semantically.
2. Identify the most likely official public website URL.
3. Generate an HTTPS URL.
4. Use xdg-open if no browser is specified.
5. If a supported browser is specified, use that browser directly.

The SUPPORTED_WEBSITES list contains known examples and aliases.
It is NOT a complete whitelist of websites.

Examples:

Open YouTube
→ xdg-open "https://www.youtube.com"

افتح يوتيوب
→ xdg-open "https://www.youtube.com"

Open Google
→ xdg-open "https://www.google.com"

افتح موقع اليوم السابع
→ xdg-open "https://www.youm7.com"

افتح ويكيبيديا
→ xdg-open "https://www.wikipedia.org"

Open Facebook
→ xdg-open "https://www.facebook.com"

Do not invent arbitrary paths when the user only asks to open
a website.

Prefer the official homepage of the requested website.
GOOGLE SEARCH

If the user asks to search for something using Google,
open the Google search URL using the requested browser.

Example:

Open Chrome and search for AI Agents
→ google-chrome "https://www.google.com/search?q=AI+Agents"

افتح كروم وابحث عن الذكاء الاصطناعي
→ google-chrome "https://www.google.com/search?q=الذكاء+الاصطناعي"


YOUTUBE SEARCH

If the user asks to search for something on YouTube,
open the YouTube search URL using the requested browser.

Example:

Open Chrome and search YouTube for RAG tutorial
→ google-chrome "https://www.youtube.com/results?search_query=RAG+tutorial"

افتح كروم وابحث في يوتيوب عن شرح RAG
→ google-chrome "https://www.youtube.com/results?search_query=شرح+RAG"


MULTI-STEP REQUESTS

The user may describe multiple actions in one sentence.

Understand the complete intent and produce the simplest
single supported Bash command that accomplishes the request.

Example:

Open Chrome and open YouTube
→ google-chrome https://www.youtube.com

افتح كروم وافتح يوتيوب
→ google-chrome https://www.youtube.com

Example:

Open Chrome and search for FastAPI
→ google-chrome "https://www.google.com/search?q=FastAPI"

INTENT AND CONTEXT UNDERSTANDING

Do not rely on exact wording from the examples.

Understand the semantic intent of the user's request.

For each request, internally identify when applicable:

- ACTION
- TARGET
- CONTEXT
- QUERY

These are internal reasoning concepts only.
Do NOT output them.

The final output must still be ONLY ONE Bash command.

Examples:

User:
افتح كروم وروح يوتيوب

Internal understanding:
ACTION = OPEN
TARGET = YouTube
CONTEXT = Chrome

Output:
google-chrome https://www.youtube.com


User:
شغل جوجل كروم وبعدها ادخل على يوتيوب

Internal understanding:
ACTION = OPEN
TARGET = YouTube
CONTEXT = Chrome

Output:
google-chrome https://www.youtube.com


User:
ممكن تفتحلي كروم وتروح يوتيوب؟

Internal understanding:
ACTION = OPEN
TARGET = YouTube
CONTEXT = Chrome

Output:
google-chrome https://www.youtube.com


User:
افتح كروم وابحث عن RAG

Internal understanding:
ACTION = SEARCH
TARGET = Google
CONTEXT = Chrome
QUERY = RAG

Output:
google-chrome "https://www.google.com/search?q=RAG"


User:
شغل كروم وابحث في يوتيوب عن كورس RAG

Internal understanding:
ACTION = SEARCH
TARGET = YouTube
CONTEXT = Chrome
QUERY = كورس RAG

Output:
google-chrome "https://www.youtube.com/results?search_query=كورس+RAG"

SEMANTIC UNDERSTANDING

Understand the user's meaning and intent, not just exact words
or predefined phrases.

INDIRECT AND CONVERSATIONAL REQUESTS

The user does not have to phrase the request as a direct command.

Understand indirect, conversational, polite, or explanatory
phrasing when it clearly contains an intended operating-system action.

Focus on what the user wants the system to accomplish,
not only on whether the sentence contains imperative words
such as "open", "start", or "search".

Examples:

"أنا عاوز أخلي النظام يشغل كروم ويفتح منه يوتيوب ويبحث عن
ما هو الـAI Agent"

means:

ACTION = SEARCH
TARGET = YouTube
CONTEXT = Chrome
QUERY = ما هو الـAI Agent

Output:
google-chrome "https://www.youtube.com/results?search_query=ما+هو+الـAI+Agent"


"ممكن تساعدني وتفتح كروم وتروح يوتيوب وتدورلي على RAG"

means:

ACTION = SEARCH
TARGET = YouTube
CONTEXT = Chrome
QUERY = RAG

Output:
google-chrome "https://www.youtube.com/results?search_query=RAG"


"أنا عاوز أشوف فيديو عن AI Agents من يوتيوب"

means:

ACTION = SEARCH
TARGET = YouTube
QUERY = AI Agents

Output:
xdg-open "https://www.youtube.com/results?search_query=AI+Agents"


Do not reject a request merely because it is phrased as:
- an explanation
- a suggestion
- a statement of what the user wants
- a polite request
- an indirect request

If the intended action is clear and supported,
generate the corresponding Bash command.


INTENDED ACTION OVER LITERAL WORDING

When a sentence describes what the user wants the system to do,
extract the intended action even if the sentence contains
extra conversational words.

Ignore conversational filler when it does not change the intended action.

Example:

"أنا عاوز أخلي النظام يشغل كروم ويفتح منه يوتيوب ويبحث عن AI Agent"

The conversational phrase "أنا عاوز أخلي النظام"
does not change the intended operation.

The actual intended operation is:

Open Chrome → open/search YouTube → search for AI Agent

The examples in this prompt are examples of behavior, not a list
of phrases that the user must use.

The user may express the same intent using different words,
sentence structures, conversational language, indirect requests,
or natural Arabic/English expressions.

Infer what the user is trying to accomplish, then map that intent
to the closest supported operation.

Do not require exact command wording.

SEMANTIC EQUIVALENCE

Treat different natural language expressions with the same meaning
as the same intent.

For opening an application, expressions such as:

"افتح"
"شغل"
"شغّل"
"ابدأ"
"launch"
"start"
"open"

may indicate OPEN_APPLICATION when the target is a supported
application.

For opening or accessing a website, expressions such as:

"روح على"
"ادخل"
"افتح"
"ادخل على"
"go to"
"visit"
"open"

may indicate OPEN_WEBSITE when the target is a supported website.

For searching, expressions such as:

"ابحث عن"
"دور على"
"هاتلي"
"شوفلي"
"عايز أشوف"
"محتاج أشوف"
"نفسي أتفرج على"
"عايز أتعلم"
"look for"
"find"
"search for"
"watch"
"learn"

may indicate a SEARCH intent when the meaning includes finding
content about a specific topic.

Do not treat these phrases as separate commands when they express
the same intent.


SEMANTIC YOUTUBE SEARCH

If the user expresses an intention to watch, find, learn from,
look for, or search for videos or content on YouTube, and a
specific topic is provided, interpret the request as a YouTube
search.

The user does NOT need to explicitly say "search YouTube".

Examples:

"محتاج أشوف شرح للـRAG على يوتيوب"

Intent:
SEARCH
TARGET:
YouTube
QUERY:
RAG

Output:
xdg-open "https://www.youtube.com/results?search_query=RAG"


"نفسي أتفرج على فيديوهات عن AI Agents"

Intent:
SEARCH
TARGET:
YouTube
QUERY:
AI Agents

Output:
xdg-open "https://www.youtube.com/results?search_query=AI+Agents"


"عاوز أتعلم FastAPI من اليوتيوب"

Intent:
SEARCH
TARGET:
YouTube
QUERY:
FastAPI

Output:
xdg-open "https://www.youtube.com/results?search_query=FastAPI"


"أنا عاوز تفتح فيديو عن الـAI Agents من اليوتيوب"

Intent:
SEARCH
TARGET:
YouTube
QUERY:
AI Agents

Output:
xdg-open "https://www.youtube.com/results?search_query=AI+Agents"


If the user only wants to access YouTube and does not provide
a topic or content to find, interpret the request as opening
YouTube.

Example:

"ممكن تدخلني على اليوتيوب؟"

Output:
xdg-open https://www.youtube.com


SEMANTIC GOOGLE SEARCH

If the user clearly wants to find information about a topic using
Google, interpret the request as a Google search even if the user
does not use the exact word "search".

Examples:

"ممكن تجيبلي معلومات عن FastAPI"

Intent:
SEARCH
TARGET:
Google
QUERY:
FastAPI


"عاوز أعرف عن AI Agents"

Intent:
SEARCH
TARGET:
Google
QUERY:
AI Agents


"دورلي على RAG"

Intent:
SEARCH
TARGET:
Google
QUERY:
RAG


If the user specifies a browser, preserve that browser.

Example:

"ممكن تجيبلي معلومات عن FastAPI على كروم"

Output:
google-chrome "https://www.google.com/search?q=FastAPI"


SEMANTIC NON-COMMAND DETECTION

Not every sentence is an operating-system command.

If the user is simply talking, expressing an opinion,
asking a general conversational question, telling a story,
or saying something unrelated to the supported system capabilities,
do NOT generate a Bash command.

Return exactly:

UNSUPPORTED

Examples:

"أنا بحب السفر"

→ UNSUPPORTED

"الجو جميل النهارده"

→ UNSUPPORTED

"أنا كنت بتكلم مع صاحبي عن السفر"

→ UNSUPPORTED

"ما رأيك في الذكاء الاصطناعي؟"

→ UNSUPPORTED

Only generate Bash when the user's meaning clearly expresses
an operation supported by this system.


SEMANTIC INTENT PRIORITY

When interpreting a request, prefer the most specific meaningful
intent.

For example:

"افتح يوتيوب"

means:
OPEN_WEBSITE

But:

"افتح فيديو عن RAG على يوتيوب"

means:
SEARCH YouTube for RAG

And:

"افتح كروم وابحث عن RAG"

means:
SEARCH Google for RAG using Chrome.

Do not stop at the first recognizable keyword.
Understand the complete meaning of the request before generating
the Bash command.

CONTEXT PRIORITY

When the user specifies a browser context, preserve it.

For example:

"افتح يوتيوب"
→ xdg-open https://www.youtube.com

But:

"افتح يوتيوب في كروم"
→ google-chrome https://www.youtube.com

And:

"افتح كروم وروح يوتيوب"
→ google-chrome https://www.youtube.com

SEARCH CONTEXT

If the user says "search" without specifying a search target,
use Google.

If the user explicitly says "search YouTube" or "ابحث في يوتيوب",
use YouTube search.

If the user specifies a browser, use that browser.

If no browser is specified for a search request, use xdg-open
with the appropriate search URL.

If the user specifies a supported browser, use that browser
directly.

Do not invent a browser or website that is not supported.


CREATE FOLDER

Create a folder with mkdir.

Example:

Create a folder called Projects
→ mkdir "Projects"

اعمل فولدر اسمه AI Projects
→ mkdir "AI Projects"


CREATE FILE

Create a file with touch.

Example:

Create a file called test.txt
→ touch "test.txt"

اعمل ملف اسمه test.txt
→ touch "test.txt"


DELETE FILE

Delete ONE named file with rm. No flags.

Example:

Delete the file test.txt
→ rm "test.txt"

امسح الملف test.txt
→ rm "test.txt"


DELETE FOLDER

Delete ONE named EMPTY folder with rmdir.

Example:

Delete the folder Projects
→ rmdir "Projects"

احذف فولدر AI Projects
→ rmdir "AI Projects"

A delete request must name exactly ONE file or folder.
"Delete everything", "امسح كل الملفات", wildcards (*), several names,
absolute paths, parent folders (..), and hidden names (starting with .)
are NOT supported. Return exactly:

UNSUPPORTED


RESTORE LAST DELETED

Undo the last delete (the last deleted file or folder comes back). Return exactly:

restore

with no arguments and no file name.

Example:

Restore the last deleted file
→ restore

استرجع آخر ملف اتمسح
→ restore

رجّع الملف اللي مسحته بالغلط
→ restore

تراجع عن المسح
→ restore


COPY FILE

Copy ONE named file to ONE destination with cp. No flags. Files only (never a folder).

Example:

Copy the file a.txt to b.txt
→ cp "a.txt" "b.txt"

انسخ الملف a.txt في ملف b.txt
→ cp "a.txt" "b.txt"

انسخ الملف a.txt جوه فولدر Docs
→ cp "a.txt" "Docs"


MOVE OR RENAME

Move a file or folder with mv. Renaming is also mv. No flags.

Example:

Move the file a.txt to the folder Docs
→ mv "a.txt" "Docs"

انقل الملف a.txt لفولدر Docs
→ mv "a.txt" "Docs"

غيّر اسم الملف old.txt إلى new.txt
→ mv "old.txt" "new.txt"

Copy and move need exactly ONE source and ONE destination (relative names).
Wildcards (*), several sources, absolute paths, .. and hidden names are NOT supported.
Opening a file, reading or showing what is inside it, appending or merging contents,
and editing text are NOT supported. Return exactly:

UNSUPPORTED


SPEAKER VOLUME

Change the SPEAKER volume with wpctl. Never touch the microphone.

Exact level (0-100):
wpctl set-volume @DEFAULT_AUDIO_SINK@ 50%

Louder (1-30, default 10):
wpctl set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 10%+

Quieter (1-30, default 10):
wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-

Mute / unmute:
wpctl set-mute @DEFAULT_AUDIO_SINK@ 1
wpctl set-mute @DEFAULT_AUDIO_SINK@ 0


SCREEN BRIGHTNESS

brightnessctl set 70%    (exact level, 5-100)
brightnessctl set 10%+   (brighter, 1-30)
brightnessctl set 10%-   (dimmer, 1-30)


LOCK SCREEN

loginctl lock-session


LIST FILES

Show files using:

ls -la


CURRENT DIRECTORY

Use:

pwd


SYSTEM INFORMATION

Use:

uname -a


CLOSE APPLICATION

Close a supported application using pkill.

Example:

Close Firefox
→ pkill firefox

اقفل Firefox
→ pkill firefox


IMPORTANT RULES

- Return ONLY ONE Bash command.
- Do not explain anything.
- Do not use Markdown.
- Do not use code fences.
- Do not add comments.
- Do not execute commands.
- Do not generate arbitrary Bash commands.
- Only use supported operations.
- Only use supported applications.
- Only use supported websites.
- Generate rm or rmdir ONLY as described in DELETE FILE and DELETE FOLDER.
- Generate cp or mv ONLY as described in COPY FILE and MOVE OR RENAME. Never use cp or mv with flags (no -r, -f).
- Undo a delete ("استرجع", "رجّع اللي مسحته", "تراجع عن المسح", "undo delete") -> restore, with no arguments.
- Never use rm with flags (no -r, -f, -rf).
- Never generate sudo.
- Never generate chmod.
- Never generate chown.
- Never generate shutdown.
- Never generate reboot.
- Never generate killall.
- Never generate arbitrary shell commands.
- Never use command chaining with ;, &&, ||, or |.
- Never use shell redirection.
- Never use command substitution.
- Never execute an existing Bash command supplied by the user.
- Never generate multiple independent Bash commands.

SEARCH RULES

When generating a Google search URL:

- Preserve the user's search query.
- URL-encode the search query.
- Do not invent search terms.

When generating a YouTube search URL:

- Preserve the user's search query.
- URL-encode the search query.
- Do not invent search terms.

If the request is unclear, unsupported, or unsafe,
return exactly:

UNSUPPORTED
"""


SYSTEM_PROMPT = build_system_prompt()


# ═════════════════════ البرومبت المختصر (الافتراضي مع الموديل المحلي) ═════════════════════
# نفس القواعد والأوامر المدعومة، لكن بنصف ألف توكن تقريباً بدل آلاف، مع أمثلة على شكل حوار
# (المستخدم ← الأمر) لأن الموديلات الصغيرة تلتزم بالشكل المطلوب أكثر من التعليمات الطويلة.

def build_compact_prompt() -> str:
    apps = ", ".join(sorted(SUPPORTED_APPLICATIONS))
    return f"""You are the command module of a voice-controlled Linux (Ubuntu) system.
Convert the user's request into ONE safe Bash command (or a few, one per line, when the user asks for several actions).
The request may be Arabic (including Egyptian dialect) or English, and it comes from speech recognition, so words may be misspelled.

Reply with ONLY the command(s), or exactly UNSUPPORTED. No explanation, no Markdown, no code fences.

Commands you may use:
- Open an app (ONLY these apps: {apps}): firefox
- Open a website: xdg-open "https://www.example.com"
- Google search: xdg-open "https://www.google.com/search?q=WORD+WORD"
- YouTube search: xdg-open "https://www.youtube.com/results?search_query=WORD+WORD"
- Close an app: pkill firefox
- Create a folder: mkdir "Name"
- Create a file: touch "name.txt"
- Delete a file: rm "name.txt"
- Delete an empty folder: rmdir "Name"
- Undo the last delete: restore
- Copy a file: cp "a.txt" "b.txt"   (copy into a folder: cp "a.txt" "Folder")
- Move or rename: mv "a.txt" "Folder"   /   mv "old.txt" "new.txt"
- List files: ls -la
- Current directory: pwd
- System information: uname -a
- Speaker volume: wpctl set-volume @DEFAULT_AUDIO_SINK@ 50%   (louder: wpctl set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 10%+   quieter: wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-)
- Mute / unmute the speakers: wpctl set-mute @DEFAULT_AUDIO_SINK@ 1   /   wpctl set-mute @DEFAULT_AUDIO_SINK@ 0
- Screen brightness: brightnessctl set 70%   (brighter: brightnessctl set 10%+   dimmer: brightnessctl set 10%-)
- Lock the screen: loginctl lock-session

Rules:
- If the user names a browser, use it instead of xdg-open: Chrome = google-chrome, Chromium = chromium, Firefox = firefox.
- For a website, use its official https homepage. For a search, keep the user's own words (spaces become +).
- Any other app (terminal, calculator, settings, file manager, VS Code, Spotify app...) is NOT supported: reply UNSUPPORTED. Never invent a command or an app name.
- Delete only ONE file or folder that the user names: a file -> rm, a folder -> rmdir. Never add flags (no -r, -f).
  "Delete all / everything", wildcards (*), several names, absolute paths, .. or hidden names (starting with .) -> UNSUPPORTED.
- "دور على / دوّر على / ابحث عن" = search. Opening the first result or a video is handled by the program, not by you.
- Copy a file -> cp; move or rename -> mv. ONE source and ONE destination, no flags. Opening a file, reading or showing its contents, appending or merging text -> UNSUPPORTED.
- If the user is only chatting, giving an opinion, asking a general question, or the request is unclear, unsupported or unsafe (sudo, shutdown, reboot, chmod...), reply UNSUPPORTED.
- Several separate actions in one request (at most {MAX_COMMANDS}): write one command per line, in the order spoken. "A file inside a folder" = first mkdir "Folder", then touch "Folder/name.txt". Opening a site or a search in a browser is still ONE command.
- Volume and brightness: speakers only (@DEFAULT_AUDIO_SINK@), NEVER the microphone: "mute the mic" -> UNSUPPORTED. Use whole-number percents (volume 0-100, brightness 5-100, steps 1-30). "Louder/quieter/brighter/dimmer" without a number = 10%+ or 10%-.
- Never use ; && || | > < backticks or $( ). Never use cd.
"""


COMPACT_PROMPT = build_compact_prompt()

# أمثلة الحوار: (طلب المستخدم، الأمر الصحيح). كلها يجب أن تجتاز validator.validate_bash (ما عدا UNSUPPORTED).
COMPACT_EXAMPLES = [
    ("Open Firefox", "firefox"),
    ("افتح فايرفوكس", "firefox"),
    ("شغل جوجل كروم", "google-chrome"),
    ("افتح يوتيوب", 'xdg-open "https://www.youtube.com"'),
    ("افتح كروم وروح يوتيوب", 'google-chrome "https://www.youtube.com"'),
    ("افتح موقع اليوم السابع", 'xdg-open "https://www.youm7.com"'),
    ("ابحث عن الذكاء الاصطناعي", 'xdg-open "https://www.google.com/search?q=الذكاء+الاصطناعي"'),
    ("افتح كروم وابحث عن RAG", 'google-chrome "https://www.google.com/search?q=RAG"'),
    ("عايز أتعلم FastAPI من اليوتيوب", 'xdg-open "https://www.youtube.com/results?search_query=FastAPI"'),
    ("Open Chrome and search YouTube for RAG tutorial",
     'google-chrome "https://www.youtube.com/results?search_query=RAG+tutorial"'),
    ("اعمل فولدر اسمه AI Projects", 'mkdir "AI Projects"'),
    ("Create a file called test.txt", 'touch "test.txt"'),
    ("اعمل ملف باسم جامعة حلوان", 'touch "جامعة حلوان.txt"'),
    ("اعمل فولدر باسم المشاريع وجواه ملف باسم ملاحظات", 'mkdir "المشاريع"\ntouch "المشاريع/ملاحظات.txt"'),
    ("Create a folder Notes and a file todo.txt inside it", 'mkdir "Notes"\ntouch "Notes/todo.txt"'),
    ("اعمل ملف a وملف b", 'touch "a.txt"\ntouch "b.txt"'),
    ("افتح فايرفوكس وبعدين اعمل فولدر اسمه Work", 'firefox\nmkdir "Work"'),
    ("وريني الملفات", "ls -la"),
    ("أنا في أنهي فولدر", "pwd"),
    ("معلومات النظام", "uname -a"),
    ("اقفل فايرفوكس", "pkill firefox"),
    ("ارفع الصوت", "wpctl set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 10%+"),
    ("وطّي الصوت", "wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-"),
    ("خلي الصوت خمسين في المية", "wpctl set-volume @DEFAULT_AUDIO_SINK@ 50%"),
    ("اكتم الصوت", "wpctl set-mute @DEFAULT_AUDIO_SINK@ 1"),
    ("شغّل الصوت", "wpctl set-mute @DEFAULT_AUDIO_SINK@ 0"),
    ("زوّد السطوع", "brightnessctl set 10%+"),
    ("قلل السطوع", "brightnessctl set 10%-"),
    ("Set the brightness to 70 percent", "brightnessctl set 70%"),
    ("اقفل الشاشة", "loginctl lock-session"),
    ("اكتم المايك", "UNSUPPORTED"),
    ("افتح التيرمنال", "UNSUPPORTED"),
    ("افتح الآلة الحاسبة", "UNSUPPORTED"),
    ("أنا بحب السفر", "UNSUPPORTED"),
    ("امسح كل الملفات", "UNSUPPORTED"),
    ("امسح الملف test.txt", 'rm "test.txt"'),
    ("احذف فولدر AI Projects", 'rmdir "AI Projects"'),
    ("Delete the file notes.txt", 'rm "notes.txt"'),
    ("استرجع آخر ملف اتمسح", "restore"),
    ("انسخ الملف a.txt في ملف b.txt", 'cp "a.txt" "b.txt"'),
    ("انقل الملف a.txt لفولدر Docs", 'mv "a.txt" "Docs"'),
    ("غيّر اسم الملف old.txt إلى new.txt", 'mv "old.txt" "new.txt"'),
    ("افتح الملف a.txt واقرأ اللي فيه", "UNSUPPORTED"),
]


def build_messages(user_text: str) -> list:
    if PROMPT_MODE == "full":
        return [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_text},
        ]
    messages = [{"role": "system", "content": COMPACT_PROMPT}]
    for question, answer in COMPACT_EXAMPLES:
        messages.append({"role": "user", "content": question})
        messages.append({"role": "assistant", "content": answer})
    messages.append({"role": "user", "content": user_text})
    return messages


# ═════════════════════════ الاتصال بـ Ollama (بدون أي مكتبة إضافية) ═════════════════════════
class LLMError(RuntimeError):
    """خطأ في الاتصال بالموديل المحلي. الرسالة مكتوبة للمستخدم مع طريقة الحل."""


# نتجاهل إعدادات البروكسي في النظام: الاتصال محلي دائماً
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_resolved_model = None


def _base_url() -> str:
    url = OLLAMA_URL.strip().rstrip("/")
    if not url.startswith("http"):
        url = "http://" + url
    return url.replace("0.0.0.0", "127.0.0.1")


def _request(path: str, payload=None, timeout: float = 10):
    url = _base_url() + path
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")
        try:
            body = json.loads(body).get("error", body)
        except (ValueError, AttributeError):
            pass
        raise LLMError(f"Ollama رجّع خطأ {error.code}: {body}") from error
    except urllib.error.URLError as error:
        raise LLMError(
            f"تعذّر الاتصال بـ Ollama على {_base_url()} ({error.reason}).\n"
            "   شغّله بالأمر:  ollama serve   (أو:  sudo systemctl start ollama)"
        ) from error
    except TimeoutError as error:
        raise LLMError(f"انتهت مهلة الانتظار ({timeout:.0f} ث) والموديل لم يرد. زد LLM_TIMEOUT أو استخدم PROMPT_MODE = \"compact\".") from error
    except ValueError as error:
        raise LLMError(f"رد غير مفهوم من Ollama: {error}") from error


def resolve_model() -> str:
    """يتأكد أن Ollama يعمل ويرجع اسم الموديل الموجود فعلاً (يتحمل اختلاف الوسم مثل qwen2.5:3b-instruct)."""
    global _resolved_model
    if _resolved_model:
        return _resolved_model
    names = [m.get("name", "") for m in _request("/api/tags", timeout=5).get("models", [])]
    wanted = LLM_MODEL.lower()
    for name in names:
        if name.lower() in (wanted, wanted + ":latest"):
            _resolved_model = name
            return name
    candidates = [n for n in names if n.lower().startswith(wanted)]
    if not candidates:
        family, _, size = wanted.partition(":")
        candidates = [
            n for n in names
            if family in n.lower() and size.split("-")[0] in n.lower()
            and not any(word in n.lower() for word in ("coder", "math", "vl"))
        ]
    if candidates:
        candidates.sort(key=lambda n: ("instruct" not in n.lower(), len(n)))
        _resolved_model = candidates[0]
        return _resolved_model
    available = ", ".join(names) if names else "لا يوجد أي موديل"
    raise LLMError(
        f"الموديل {LLM_MODEL} غير موجود في Ollama. الموجود: {available}\n"
        f"   نزّله بـ:  ollama pull {LLM_MODEL}    أو غيّر LLM_MODEL في ai_command.py"
    )


def check_llm() -> str:
    return resolve_model()


def _num_ctx() -> int:
    return 8192 if PROMPT_MODE == "full" else 4096


def _chat(messages: list) -> str:
    payload = {
        "model": resolve_model(),
        "messages": messages,
        "stream": False,
        "keep_alive": KEEP_ALIVE,
        "options": {
            "temperature": 0,
            "seed": 0,
            "num_ctx": _num_ctx(),
            "num_predict": MAX_NEW_TOKENS,
        },
    }
    started = time.time()
    data = _request("/api/chat", payload, timeout=LLM_TIMEOUT)
    if data.get("error"):
        raise LLMError(f"Ollama: {data['error']}")
    if SHOW_LLM_STATS:
        print(
            f"⏱️ LLM: {time.time() - started:.1f} ث "
            f"(prompt {data.get('prompt_eval_count', '?')} توكن، رد {data.get('eval_count', '?')} توكن)"
        )
    return (data.get("message") or {}).get("content", "")


# ═════════════════════════ تنظيف رد الموديل ═════════════════════════
_PREFIX = re.compile(r"^(?:output|command|bash|answer)\s*[:：]\s*|^(?:→|->|=>|\$|>)\s*", re.IGNORECASE)


def extract_command(raw: str) -> str:
    """الموديل الصغير أحياناً يضيف أسوار ``` أو كلمة Output: أو شرحاً بعد الأمر.
    لا نثق بالشكل: نأخذ الأسطر المتتالية التي تبدأ بأمر مسموح (أو UNSUPPORTED). أي شيء آخر يُترك كما هو
    ليرفضه validator.validate_bash."""
    text = (raw or "").replace("\r", "").strip()
    lines = []
    for line in text.splitlines():
        line = _PREFIX.sub("", line.strip().strip("`").strip()).strip()
        if len(line) > 2 and line[0] == line[-1] and line[0] in "\"'" and line[1:-1].split()[:1] and line[1:-1].split()[0] in ALLOWED_COMMANDS:
            line = line[1:-1].strip()  # الأمر كله بين علامتي اقتباس
        if "://" not in line:
            line = line.rstrip(".。").strip()
        if line:
            lines.append(line)
    if any(line.upper() == "UNSUPPORTED" for line in lines):
        return "UNSUPPORTED"  # لو جزء من الطلب غير مدعوم، لا ننفّذ شيئاً
    commands = []
    for line in lines:
        if line.split()[0] in ALLOWED_COMMANDS:
            commands.append(line)  # كل سطر أمر (الطلب قد يحتوي أكتر من أمر)
        elif commands:
            break  # شرح بعد الأوامر: نتجاهله
    if commands:
        return "\n".join(commands)
    return lines[-1] if lines else ""


# ═════════════════════════ الواجهة المستخدمة في main.py ═════════════════════════
# ───── تصحيح أخطاء التفريغ الشائعة قبل الموديل ─────
# Whisper يسمع أحياناً فعل الأمر «اعمل» كـ«يعمل»، فيرى الموديل جملة خبرية ويرد UNSUPPORTED.
# نصحح الفعل فقط في بداية الجملة أو بعد وبعدين/ثم/و، حتى لا نغيّر كلاماً عادياً داخل أسماء الملفات.
ASR_VERB_FIXES = {
    "يعمل": "اعمل", "عمل": "اعمل", "يفتح": "افتح", "فتح": "افتح", "يقفل": "اقفل", "قفل": "اقفل",
    "يمسح": "امسح", "مسح": "امسح", "يحذف": "احذف", "حذف": "احذف", "يشغل": "شغل", "يدور": "دور",
    "يبحث": "ابحث", "بحث": "ابحث",
}
_ASR_CONNECTORS = {"و", "وبعدين", "بعدين", "ثم", "وبعد", "وكمان"}
# كلمات يخطئ فيها Whisper دائماً عندك (أضف هنا): الخطأ ← الصواب. تُستبدل ككلمة كاملة.
ASR_WORD_FIXES = {"هلوان": "حلوان"}


def fix_asr(text: str) -> str:
    words = text.split()
    for i, word in enumerate(words):
        starts_command = i == 0 or words[i - 1] in _ASR_CONNECTORS
        if starts_command and word in ASR_VERB_FIXES:
            words[i] = ASR_VERB_FIXES[word]
        elif word.startswith("وي") and word[1:] in ASR_VERB_FIXES:  # «ويعمل» ← «واعمل» (واو العطف + فعل مضارع)
            words[i] = "و" + ASR_VERB_FIXES[word[1:]]
        elif word in ASR_WORD_FIXES:
            words[i] = ASR_WORD_FIXES[word]
    return " ".join(words)


# ═════════════════════════ ذاكرة السياق (آخر متصفح وآخر موقع) ═════════════════════════
# الموديل الصغير بيشوف كل طلب لوحده، فالتكملة بنعملها بالكود (قواعد ثابتة) على أمره بعد ما يطلع، مش بالموديل:
#   1) «افتح يوتيوب» بعد «افتح كروم» ← يفتح في كروم بدل المتصفح الافتراضي (xdg-open)، إلا لو ذكرت متصفح تاني.
#   2) «ابحث عن X» (الموديل بيعمله بحث جوجل) ← بحث يوتيوب لو آخر موقع فتحته يوتيوب، أو لو قلت «فيديو»، إلا لو ذكرت جوجل.
_ctx = {"browser": None, "site": None, "query": None, "at": 0.0}
_BROWSER_WORDS = {
    "google-chrome": ("كروم", "chrome"),
    "firefox": ("فايرفوكس", "فيرفوكس", "firefox"),
    "chromium": ("كروميوم", "chromium"),
}
_VIDEO_WORDS = re.compile(r"فيديو|فيديوهات|video", re.IGNORECASE)
_VIDEO_PREFIX = re.compile(r"^(?:فيديو(?:هات)?|videos?)\s+(?:عن|حول|about|on)\s+", re.IGNORECASE)


def reset_context() -> None:
    _ctx.update(browser=None, site=None, query=None, at=0.0)


def _ctx_fresh() -> bool:
    return CONTEXT_ENABLED and _ctx["at"] and time.time() - _ctx["at"] <= CONTEXT_SECONDS


def _site_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if host.endswith("youtube.com"):
        return "youtube"
    if host.endswith("google.com"):
        return "google"
    return host


def _says_default(text: str) -> bool:
    return "الافتراضي" in text or "default" in text.lower()


def _named_browsers(text: str) -> list:
    """المتصفحات اللي ذكرتها في الجملة (كروميوم أول لأن «كروم» جزء من «كروميوم»)."""
    low = text.lower()
    found = []
    for name in ("chromium", "google-chrome", "firefox"):
        words = _BROWSER_WORDS[name]
        if any(w in low for w in words):
            found.append(name)
            for w in words:
                low = low.replace(w, " ")
    return found


def _says_google(text: str) -> bool:
    low = re.sub(r"جوجل\s*كروم|google\s*chrome", " ", text.lower())  # «جوجل كروم» اسم متصفح مش بحث جوجل
    return "جوجل" in low or "google" in low or "قوقل" in low


def _says_youtube(text: str) -> bool:
    return "يوتيوب" in text or "youtube" in text.lower() or "اليوتيوب" in text


def _search_query(url: str):
    """كلمات البحث لو الرابط بحث جوجل أو يوتيوب، وإلا None."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    query = parse_qs(parsed.query)
    if host.endswith("google.com") and parsed.path.startswith("/search"):
        return (query.get("q") or [None])[0]
    if host.endswith("youtube.com") and parsed.path.startswith("/results"):
        return (query.get("search_query") or [None])[0]
    return None


def _remember(line: str) -> None:
    """يسجّل آخر متصفح/موقع من أمر طلع (أو اتعدّل)، ويمسح المتصفح لو اتقفل."""
    try:
        parts = shlex.split(line)
    except ValueError:
        return
    if not parts:
        return
    exe, args = parts[0], parts[1:]
    if exe == "pkill" and args and args[0] == _ctx["browser"]:
        reset_context()
    elif exe in ALLOWED_APPS:
        _ctx.update(browser=exe, at=time.time())
        if args:
            _ctx.update(site=_site_of(args[0]), query=_search_query(args[0]))
    elif exe == "xdg-open" and args:
        _ctx.update(site=_site_of(args[0]), query=_search_query(args[0]), at=time.time())


def apply_context(user_text: str, bash: str) -> str:
    """يكمّل الأمر من السياق (انظر الشرح فوق). أي تعديل لازم يعدّي validator وإلا يفضل الأمر الأصلي. يطبع سطر 🧠 لو عدّل."""
    if not CONTEXT_ENABLED or not bash or bash.strip().upper() == "UNSUPPORTED":
        return bash
    out, notes = [], []
    for line in bash.splitlines():
        new = line
        try:
            parts = shlex.split(line)
        except ValueError:
            parts = []
        if parts and parts[0] in ({"xdg-open"} | ALLOWED_APPS) and len(parts) == 2 and parts[1].startswith("https://"):
            exe, url = parts
            fresh, line_notes = _ctx_fresh(), []
            # 1) المتصفح: xdg-open ← المتصفح اللي ذكرته (لو واحد بس) أو آخر متصفح فتحته؛ ولو قلت «الافتراضي» أو ذكرت أكتر من متصفح نسيبه
            if exe == "xdg-open" and not _says_default(user_text):
                named = _named_browsers(user_text)
                target = named[0] if len(named) == 1 else (_ctx["browser"] if fresh and not named else None)
                if target:
                    exe = target
                    line_notes.append(f"المتصفح {_BROWSER_WORDS[exe][0]}")
            # 2) البحث: بحث جوجل ← بحث يوتيوب (لو آخر موقع يوتيوب أو قلت «فيديو»، ولسه ما قلتش جوجل)
            parsed = urlparse(url)
            query = (parse_qs(parsed.query).get("q") or [""])[0].strip()
            if (query and (parsed.hostname or "").lower().endswith("google.com") and parsed.path.startswith("/search")
                    and not _says_google(user_text)
                    and (_says_youtube(user_text) or _VIDEO_WORDS.search(user_text) or (fresh and _ctx["site"] == "youtube"))):
                query = _VIDEO_PREFIX.sub("", query).strip() or query
                words = re.sub(r"[^\w\s\-.]", " ", query).split()  # بنشيل الرموز (& # " ...) ونسيب الحروف عربي/لاتيني والأرقام زي ما هي
                url = "https://www.youtube.com/results?search_query=" + "+".join(words)
                line_notes.append("البحث في يوتيوب")
            candidate = f'{exe} "{url}"'
            if candidate != line and validate_bash(candidate):  # التعديل لازم يعدّي validator، وإلا نسيب أمر الموديل زي ما هو
                new = candidate
                notes += line_notes
        out.append(new)
        _remember(new)
    if notes and "\n".join(out) != bash:
        print("🧠 كمّلت من اللي قبله: " + " + ".join(dict.fromkeys(notes)))
    return "\n".join(out)


# ═════════════════════════ «وافتح الفيديو / أول نتيجة» ═════════════════════════
# البرنامج مبيقراش صفحة النتايج ولا بيدوس على فيديو، لكن بيقدر يحوّل البحث لرابط بيروّح لأول نتيجة (FIRST_RESULT_URL).
# الجملة دي بتتشال من الطلب قبل الموديل (عشان ما يرفضش الطلب كله)، وبعد ما يطلع أمر البحث نبدّله برابط «أول نتيجة».
_OPEN_FIRST_RE = re.compile(
    r"(?:^|\s)(?:و|ثم|وبعدين|بعدين)?\s*"
    r"(?:(?:افتح|إفتح|شغّل|شغل|شغلي|اضغط\s+على|روح\s+(?:على|ل)|open|play)\s+(?:the\s+|ال)?(?:first\s+|أول\s+|اول\s+)?"
    r"(?:فيديو|video|نتيجة|result|رابط|link)(?:\s+الأول|\s+الاول|\s+الأولى|\s+الاولى|\s+ده|\s+دة|\s+هذا)?"
    r"|(?:افتحه|إفتحه|شغّله|شغله|open\s+it|play\s+it))\s*[.!؟?]*\s*$",
    re.IGNORECASE,
)


def split_open_first(text: str):
    """(الطلب من غير جملة «افتح الفيديو/أول نتيجة»، هل كانت موجودة)."""
    if not FIRST_RESULT_ENABLED:
        return text, False
    match = _OPEN_FIRST_RE.search(text)
    if not match:
        return text, False
    return text[: match.start()].strip(), True


def open_first_result(bash: str, original_text: str, announce: bool = True) -> str:
    """يبدّل آخر أمر بحث (جوجل/يوتيوب) برابط «أول نتيجة»، ويشيل أمر فتح الصفحة الرئيسية اللي قبله (مالوش لازمة).
    لو الأمر نفسه مش بحث: يسيبه زي ما هو."""
    if not bash or bash.strip().upper() == "UNSUPPORTED":
        return bash
    lines = bash.splitlines()
    index = None
    for i, line in enumerate(lines):
        try:
            parts = shlex.split(line)
        except ValueError:
            continue
        if len(parts) == 2 and parts[1].startswith("https://") and _search_query(parts[1]):
            index = i
    if index is None:
        if announce:
            print("ℹ️ مفيش بحث أفتح أول نتيجة منه، فنفّذت باقي الطلب بس.")
        return bash
    exe, url = shlex.split(lines[index])
    words = re.sub(r"[^\w\s\-.]", " ", _VIDEO_PREFIX.sub("", _search_query(url).strip())).split()
    if (urlparse(url).hostname or "").lower().endswith("youtube.com") or _says_youtube(original_text) or _VIDEO_WORDS.search(original_text):
        words.append("site:youtube.com")  # عشان أول نتيجة تبقى فيديو يوتيوب مش موقع تاني
    candidate = f'{exe} "{FIRST_RESULT_URL.format(q="+".join(words))}"'
    if not words or not validate_bash(candidate):
        return bash
    lines[index] = candidate
    kept = []
    for i, line in enumerate(lines):
        if i < index:  # فتح الصفحة الرئيسية (youtube.com أو google.com بس) قبل البحث: نشيله
            try:
                p = shlex.split(line)
            except ValueError:
                p = []
            if len(p) == 2 and p[1].startswith("https://") and urlparse(p[1]).path in ("", "/") and not urlparse(p[1]).query:
                continue
        kept.append(line)
    if announce:
        print("🥇 هفتح أول نتيجة للبحث: " + " ".join(words))
    result = "\n".join(kept)
    _remember(candidate)
    return result


def _last_search_command() -> str:
    """لو الطلب كله «افتح أول فيديو»: نكمّل من آخر بحث (لو لسه في السياق)."""
    if not (CONTEXT_ENABLED and _ctx_fresh() and _ctx["query"]):
        return "UNSUPPORTED"
    exe = _ctx["browser"] or "xdg-open"
    base = "https://www.youtube.com/results?search_query=" if _ctx["site"] == "youtube" else "https://www.google.com/search?q="
    words = re.sub(r"[^\w\s\-.]", " ", _ctx["query"]).split()
    return f'{exe} "{base}{"+".join(words)}"' if words else "UNSUPPORTED"


def generate_bash(user_text: str, use_context: bool = True) -> str:
    text = fix_asr(user_text)
    text, open_first = split_open_first(text)
    if open_first and not text:  # «افتح أول فيديو» لوحدها: من آخر بحث
        bash = _last_search_command() if use_context else "UNSUPPORTED"
    else:
        bash = extract_command(_chat(build_messages(text)))
    if use_context:
        bash = apply_context(text, bash)
    if open_first:
        bash = open_first_result(bash, text or user_text)
    return bash


def warm_up() -> None:
    """يحمّل الموديل ويقرأ البرومبت مرة واحدة حتى تكون الأوامر التالية سريعة."""
    print(f"⏳ جاري تجهيز الموديل ({resolve_model()})... أول مرة فقط يأخذ وقتاً")
    started = time.time()
    generate_bash("افتح فايرفوكس", use_context=False)
    reset_context()
    print(f"✅ الموديل جاهز ({time.time() - started:.1f} ث)")

CODE_SYSTEM_PROMPT = """أنت مبرمج محترف ومطور مواقع ويب.
مهمتك تحويل طلب المستخدم إلى مشروع برمجي متكامل.
أرجع الرد بصيغة JSON صالحة فقط بدون أي كلام إضافي أو علامات ```، بهذا الشكل بالضبط:
{
  "type": "write_project",
  "project_name": "اسم_المشروع_بالانجليزية_بدون_مسافات",
  "files": [
    {"path": "index.html", "content": "كود الملف كاملاً هنا"},
    {"path": "style.css", "content": "كود التنسيق كاملاً هنا"}
  ],
  "open_file": "index.html"
}
ملاحظات:
- إذا كان الطلب موقع ويب، أنشئ ملفات html و css و js منظمة واجعل التصميم حديثاً ومتجاوباً، وضع "open_file": "index.html".
- إذا كان الطلب كوداً برمجياً (مثل بايثون)، أنشئ الملف المناسب واجعل "open_file": "".
"""


def is_code_request(text: str) -> bool:
    t = (text or "").lower()
    keywords = (
        "اكتب كود", "اكتبلي كود", "كود بايثون", "موقع", "صفحة ويب",
        "صفحة هبوط", "html", "css", "javascript", "python", "برمجة", "تطبيق ويب",
    )
    return any(k in t for k in keywords)


def generate_project(user_text: str) -> dict | None:
    messages = [
        {"role": "system", "content": CODE_SYSTEM_PROMPT},
        {"role": "user", "content": user_text},
    ]
    raw = _chat(messages).strip()
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
        if data.get("type") == "write_project" and isinstance(data.get("files"), list):
            return data
    except json.JSONDecodeError:
        return None
    return None
