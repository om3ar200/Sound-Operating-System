#🎙️ Sound Operating System (Sound OS)

مساعد صوتي عربي ذكي للتحكم بنظام لينكس بالصوت الطبيعي، يعمل محلياً بالكامل دون إرسال ملفاتك الصوتية إلى السحابة، مع واجهة ويب تفاعلية، ونظام حماية صارم للأوامر، ودعم توليد الأكواد وبناء المواقع.

🧠 كيف يعمل النظام؟

flowchart LR
    A[🎤 استماع دائم<br/>wake_word.py] -->|كلمة التنبيه أو اختصار| B[🎚️ تسجيل وتحسين الصوت<br/>final_code.py + audio_utils.py]
    B -->|تحويل الصوت لنص عربي<br/>Faster-Whisper| C[🤖 فهم الطلب<br/>ai_command.py - Ollama / Groq]
    C -->|أمر نظام| D{🛡️ فحص الأوامر<br/>validator.py}
    C -->|طلب برمجة أو موقع| E{🛡️ فحص الملفات<br/>validate_project_payload}
    D -->|آمن| F[⚙️ تنفيذ آمن<br/>terminal.py]
    E -->|آمن| G[📁 كتابة المشروع وفتحه<br/>execute_project_write]
    F -->|حذف إلى السلة| H[🗑️ سلة المحذوفات<br/>trash_bin.py]
    F --> I[🔊 نطق النتيجة بالعربية<br/>speak.py - Piper TTS]
    G --> I
    A -.->|تحديث الحالة والمزاج| J[🖥️ واجهة الويب<br/>gui.py + gui_page.html]
    I -.->|تحديث الحالة| J


✨ أبرز المميزات

🎙️ كلمة تنبيه وبصمة صوتية مخصصة: يلتقط كلمة التنبيه والأوامر المباشرة محلياً عبر مطابقة القوالب الصوتية (MFCC + DTW) أو عبر Whisper، مع إمكانية تسجيل صوتك الشخصي (--enroll).

🗣️ فهم العربية وتحويلها لأوامر: يعتمد على faster-whisper (large-v3) مع فلاتر تحسين الصوت وتقليل الضوضاء (final_code.py)، ثم يحوّل الطلب إلى أوامر نظام عبر Ollama (qwen2.5:3b) أو Groq.

💻 كتابة الأكواد وبناء المواقع: يحوّل طلبات البرمجة وبناء صفحات الويب إلى مشاريع منظمة (HTML / CSS / JS / Python) داخل مجلد آمن (~/SoundOS_Projects) ويفتحها تلقائياً في المتصفح.

🛡️ أمان قبل التنفيذ وسلة محذوفات: يفحص validator.py كل أمر ويمنع معاملات الـ Shell الخطيرة (;، |، >) والمسارات الحساسة (/etc، /root)، كما ينقل الملفات المحذوفة إلى سلة محذوفات محلية (trash_bin.py) تتيح استعادة آخر عنصر محذوف عبر أمر restore.

🔊 نطق عربي للنتائج: يترجم الأوامر المنفذة إلى جمل عربية واضحة عبر Piper TTS (ar_JO-kareem-medium) أو espeak-ng مع ذاكرة تخزين مؤقت لتسريع الاستجابة.

🖥️ واجهة ويب تفاعلية: لوحة تحكم عربية (gui.py + gui_page.html) تعرض شخصية روبوت تتفاعل مع حالة المساعد، وتتيح قياس مستوى الميكروفون، وضبط الأوضاع، وإدارة اختصارات لوحة المفاتيح.

🛠️ الأوامر المدعومة

الفئة

أمثلة على المهام المدعومة

التطبيقات والمواقع

فتح أو إغلاق firefox وgoogle-chrome وchromium، وفتح المواقع والبحث في Google وYouTube مع فتح أول نتيجة

إدارة الملفات

إنشاء ملف أو مجلد، عرض الملفات، النقل والنسخ، الحذف الآمن إلى السلة، واستعادة آخر عنصر محذوف

البرمجة والمواقع

إنشاء مشاريع برمجية ومواقع ويب متكاملة داخل ~/SoundOS_Projects وفتحها في المتصفح

النظام والصوت

عرض معلومات النظام، رفع/خفض/كتم السماعات (wpctl)، تعديل السطوع (brightnessctl)، وقفل الشاشة

الميكروفون والمساعد

التبديل بين أوضاع الميكروفون المحفوظة، رفع/خفض الحساسية، معايرة مستوى الصوت، وفتح الواجهة

🚀 التثبيت والإعداد (على لينكس Ubuntu / Debian)

1. استنساخ المستودع وتثبيت حزم النظام

git clone https://github.com/om3ar200/Sound-Operating-System.git
cd Sound-Operating-System

sudo apt update
sudo apt install -y python3-venv python3-dev portaudio19-dev espeak-ng zstd brightnessctl


2. إنشاء البيئة الافتراضية وتثبيت مكتبات بايثون

python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt


3. تجهيز الصوت العربي (Piper TTS)

يقوم السكربت بتثبيت espeak-ng وpiper-tts وتنزيل نموذج الصوت العربي ar_JO-kareem-medium:

chmod +x setup_voice.sh
./setup_voice.sh


4. تثبيت وتشغيل نموذج الذكاء الاصطناعي (Ollama)

curl -fsSL https://ollama.com/install.sh | sh
ollama serve &
ollama pull qwen2.5:3b


(اختياري: لنتائج أفضل في كتابة المواقع والأكواد، يمكنك سحب qwen2.5-coder:7b وتعيينه في ai_command.py).

5. تسجيل كلمة التنبيه بصوتك (اختياري لوضع القوالب)

python main.py --enroll


▶️ التشغيل والاستخدام

تشغيل المساعد الصوتي:

./run_main.sh


تشغيل الواجهة الرسومية (Web GUI):

./gui.sh


أوضاع الاختبار والمعايرة:

python main.py --text         # تجربة الأوامر كتابياً دون ميكروفون
python main.py --enter        # التسجيل عند الضغط على Enter
python main.py --dry          # عرض الأمر المولّد دون تنفيذه فعلياً
python final_code.py --level  # فحص ومعايرة مستوى الميكروفون


التشغيل التلقائي مع النظام (systemd):

./install_autostart.sh         # التشغيل تلقائياً مع الجلسة الرسومية
./install_autostart.sh --boot  # التشغيل عند إقلاع النظام
./uninstall_autostart.sh       # لإيقاف وإلغاء التشغيل التلقائي


🏗️ هيكل الملفات الرئيسي

Sound-Operating-System/
├── main.py                  # المنسّق الرئيسي لدورة حياة الأمر الصوتي
├── wake_word.py             # اكتشاف كلمة التنبيه (MFCC/DTW أو Whisper) وتسجيل البصمات
├── final_code.py            # تحسين الصوت وتحويله لنص عربي عبر Faster-Whisper
├── audio_utils.py           # إعادة تشكيل تردد الصوت (Resampling)
├── ai_command.py            # تحويل الطلب لأمر Bash أو مشروع برمجي عبر Ollama/Groq
├── validator.py             # جدار الحماية لفحص الأوامر ومسارات المشاريع
├── terminal.py              # تنفيذ الأوامر بأمان وكتابة ملفات المشاريع
├── trash_bin.py             # سلة المحذوفات المحلية ودعم الاستعادة (restore)
├── command_spec.py          # مواصفات الأوامر والتطبيقات المدعومة
├── speak.py & speak_diag.py # النطق العربي للنتائج وتشخيص محركات الصوت
├── mic_control.py           # التحكم بحجم صوت الميكروفون وكتمه
├── mic_modes.py             # إدارة أوضاع حساسية الميكروفون المسماة
├── shortcuts.py & trigger.py# اختصارات لوحة المفاتيح ومحفزات الطرفية
├── gui.py & gui_page.html   # خادم وواجهة التحكم الرسومية عبر المتصفح
├── robot_signal.py          # تحديث حالة شخصية الروبوت في الواجهة
├── sound_clock.py           # منع التقاط صدى صوت المساعد نفسه
└── *.sh                     # سكربتات التثبيت والتشغيل التلقائي


📚 مراجع إضافية

راجع ملف COMMANDS_AND_SOUNDS.md للاطلاع على تفاصيل النغمات الصوتية وتردداتها وإعدادات تقليل الضوضاء.
