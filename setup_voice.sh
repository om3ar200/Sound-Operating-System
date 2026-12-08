#!/bin/bash
# يثبّت صوت الرجل الذي يشرح الأوامر بعد تنفيذها (شغّله مرة واحدة، يحتاج إنترنت):
#   1) espeak-ng: محرك احتياطي سريع (صوته آلي) عبر apt
#   2) Piper + صوت kareem العربي (رجل، أوضح وأطبع) داخل venv المشروع
cd "$(dirname "$(readlink -f "$0")")" || exit 1

for v in venv ../venv ../../venv; do
    if [ -f "$v/bin/activate" ]; then
        source "$v/bin/activate"
        break
    fi
done

echo "1/3 espeak-ng (محرك احتياطي)..."
sudo apt install -y espeak-ng || echo "⚠️ تعذّر تثبيت espeak-ng، نكمل بدونه"

echo "2/3 piper-tts..."
pip install piper-tts || echo "⚠️ تعذّر تثبيت piper-tts، سيُستعمل espeak-ng"

echo "3/3 تحميل صوت kareem (Piper، جودة متوسطة)..."
mkdir -p voices
BASE="https://huggingface.co/rhasspy/piper-voices/resolve/main/ar/ar_JO/kareem/medium"
if curl -L --fail -o voices/ar_JO-kareem-medium.onnx "$BASE/ar_JO-kareem-medium.onnx" \
   && curl -L --fail -o voices/ar_JO-kareem-medium.onnx.json "$BASE/ar_JO-kareem-medium.onnx.json"; then
    echo "✅ تم تحميل الصوت"
else
    rm -f voices/ar_JO-kareem-medium.onnx voices/ar_JO-kareem-medium.onnx.json
    echo "⚠️ تعذّر تحميل الصوت (حمّله يدوياً من huggingface.co/rhasspy/piper-voices إلى فولدر voices)"
fi

echo "تجربة الصوت..."
python -c "import speak; print('المحرك:', speak.available_engine()); speak.say('تم إنشاء فولدر باسم تجربة')"
