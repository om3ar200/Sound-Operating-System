"""ساعة الأصوات اللي البرنامج نفسه بيطلّعها (صفارات + كلام ديف): آخر لحظة خلص فيها صوت.
المستمع (wake_word.WakeListener) بيتجاهل أي عبارة بدأت قبل بعدها بشوية، لأنها غالباً صدى صوتنا (خصوصاً لو الجملة بتنطق
اسم وضع أو كلمة أمر)، فمنع إن البرنامج يسمع نفسه ويفعّل وضعاً ورا التاني."""
import time

_end = 0.0


def mark(duration: float = 0.0) -> None:
    """نداء عند بداية صوت (duration = مدته المتوقعة) أو عند نهايته (duration = 0)."""
    global _end
    _end = max(_end, time.time() + duration)


def last_end() -> float:
    return _end
