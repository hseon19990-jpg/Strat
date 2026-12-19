"""وضع «الرشق فقط» (Lite Mode).

زر واحد للمالك يلغي كل شيء ويُبقي فقط:
  1) 🔥 الرشق (ستوري، تفاعل، تصويت... بالحسابات التي يملك البوت جلستها).
  2) 🔗 رابط الإحالة (مكافأته بالنقاط دائماً).

وزر ثانٍ يُرجع كل شيء كما كان. الوضع مجرّد علم واحد في الإعدادات
(`lite_mode`)؛ لا يُحذف ولا يُعدَّل أي إعداد أو بيانات أخرى، ولذلك
«الإرجاع» يعيد البوت تماماً إلى حالته السابقة.

ما يفعله الوضع عند تفعيله (للأعضاء فقط، المالك لا يتأثر أبداً):
- القائمة الرئيسية: زران فقط (رشق + رابط الإحالة).
- بوابة تمنع أي زر/أمر/رسالة خارج الرشق والإحالة.
- مكافأة الإحالة تُجبَر على «نقاط».
- المهام الدورية غير المرتبطة بالرشق تتوقف مؤقتاً.

لا تُمنع أبداً:
- ``successful_payment``: المال سُحب فعلاً فيجب أن يُعالج دائماً.
- فواتير الرشق بالنجوم، وشحن نجوم بوت الإيميلات (ebtopup).
"""

import functools
import time

from telegram import Update
from telegram.ext import ApplicationHandlerStop

from . import shared as _shared
globals().update({key: value for key, value in vars(_shared).items() if not key.startswith("__")})


# get_setting/set_setting يعيشان في users.py وليسا في shared. هذه الوحدة تُستورد
# مبكراً (من application.py) قبل أن يوزّع __init__ الأسماء المشتركة، فلا تصلها
# الدالتان تلقائياً. نستوردهما عند الاستدعاء بدل الاعتماد على التوزيع.
def get_setting(key):
    from .users import get_setting as _get_setting
    return _get_setting(key)


def set_setting(key, value):
    from .users import set_setting as _set_setting
    return _set_setting(key, value)

LITE_SETTING_KEY = "lite_mode"

# ملاحظة تظهر في شاشات الإحالة (النقاط قد تُصفَّر، والإحالة تُحتسب من جديد عند إعادة التفعيل).
REFERRAL_RESET_NOTE = (
    "📌 *ملاحظة:* البوت يعيد معلوماته دائماً، فقد تُصفَّر النقاط فجأة. "
    "وفي الوقت نفسه بإمكان أي شخص أن يفعّل البوت عبر رابطك مرة أخرى، وتُحسب لك الإحالة من جديد."
)
_CACHE_SECONDS = 2.0
_cache = {"at": 0.0, "value": False}

LITE_BLOCK_ALERT = "🚫 هذه الخدمة متوقفة حالياً. المتاح الآن: الرشق ورابط الإحالة."
LITE_BLOCK_TEXT = (
    "🚫 هذه الخدمة متوقفة حالياً.\n"
    "المتاح الآن: 🔥 الرشق و 🔗 رابط الإحالة.\n\n"
    "أرسل /start لفتح القائمة."
)

# أزرار مسموحة بالضبط
_ALLOWED_CALLBACKS = {
    "main_menu",
    "noop",
    "referral",
    "referral:my_link",
    "check_mandatory_join",
    "skip_mandatory_gate",
}
# بادئات مسموحة: كل خطوات الرشق (raksh_menu / raksh_cancel / raksh: ...)
# rc: = اختبار «أنا لست روبوت» للأعضاء الجدد (شرط لاحتساب الإحالة).
_ALLOWED_CALLBACK_PREFIXES = ("raksh", "join_verify:", "rc:")
# أوامر مسموحة
_ALLOWED_COMMANDS = {"start", "raksh", "cancel"}
# فواتير مسموحة (النجوم): الرشق + شحن بوت الإيميلات
_ALLOWED_PAYLOAD_PREFIXES = ("raksh_stars:", "ebtopup_stars:")
_ALLOWED_START_PREFIX = "/start ebtopup_"


def is_lite_mode_on() -> bool:
    """القراءة المباشرة من الإعدادات (بدون كاش)."""
    try:
        return str(get_setting(LITE_SETTING_KEY) or "0").strip() == "1"
    except Exception:
        return False


def _lite_on_cached() -> bool:
    now = time.monotonic()
    if now - _cache["at"] > _CACHE_SECONDS:
        try:
            _cache["value"] = is_lite_mode_on()
        except Exception:
            # عند فشل القراءة نفتح البوت بدل قفله بخطأ مؤقت.
            _cache["value"] = False
        _cache["at"] = now
    return _cache["value"]


def reset_lite_cache() -> None:
    _cache["at"] = 0.0


def set_lite_mode(enabled: bool) -> None:
    set_setting(LITE_SETTING_KEY, "1" if enabled else "0")
    reset_lite_cache()


def lite_status_label() -> str:
    return "مفعّل 🧊" if is_lite_mode_on() else "معطّل ✅"


def lite_guard(job_callback):
    """يغلّف مهمة دورية غير مرتبطة بالرشق: تتوقف أثناء وضع الرشق فقط."""

    @functools.wraps(job_callback)
    async def _wrapped(*args, **kwargs):
        if _lite_on_cached():
            return None
        return await job_callback(*args, **kwargs)

    return _wrapped


def _command_name(text: str) -> str:
    first = (text or "").split(maxsplit=1)[0] if text else ""
    return first.lstrip("/").split("@", 1)[0].lower()


def _callback_allowed(data: str) -> bool:
    data = data or ""
    return data in _ALLOWED_CALLBACKS or data.startswith(_ALLOWED_CALLBACK_PREFIXES)


async def lite_gate(update: Update, context) -> None:
    """تعمل قبل بوابة الصيانة (group=-2) وتوقف أي تحديث خارج الرشق والإحالة."""
    user = update.effective_user
    if not user or user.id == OWNER_ID:
        return
    if not _lite_on_cached():
        return

    pre_checkout = getattr(update, "pre_checkout_query", None)
    if pre_checkout is not None:
        if (pre_checkout.invoice_payload or "").startswith(_ALLOWED_PAYLOAD_PREFIXES):
            return
        # رفض الفاتورة قبل الدفع آمن: العضو لا يُخصم منه شيء.
        try:
            await pre_checkout.answer(ok=False, error_message="هذه الخدمة متوقفة حالياً.")
        except Exception:
            pass
        raise ApplicationHandlerStop

    query = getattr(update, "callback_query", None)
    if query is not None:
        if _callback_allowed(query.data):
            return
        try:
            await query.answer(LITE_BLOCK_ALERT, show_alert=True)
        except Exception:
            pass
        raise ApplicationHandlerStop

    message = update.effective_message
    chat = update.effective_chat
    if message is None or chat is None or chat.type != "private":
        return  # تحديثات المجموعات/القنوات/الأعضاء لا تخص قوائم الأعضاء
    if getattr(message, "successful_payment", None):
        return  # المال سُحب فعلاً: تُعالج الدفعة دائماً

    if getattr(message, "contact", None):
        return  # مشاركة رقم العضو نفسه ضمن خطوات التحقق
    text = message.text or ""
    if text.startswith("/"):
        if _command_name(text) in _ALLOWED_COMMANDS or text.startswith(_ALLOWED_START_PREFIX):
            return
        await _reply_blocked(message)
        raise ApplicationHandlerStop

    # نص حر: مسموح فقط داخل خطوة رشق جارية (رابط/كمية/...)
    if text and context.user_data.get("raksh_step"):
        return
    # القنوات الإجبارية قد تحتاج رداً نصياً قبل القائمة
    if text and context.user_data.get("state") == "await_mandatory_join":
        return

    await _reply_blocked(message)
    raise ApplicationHandlerStop


async def _reply_blocked(message) -> None:
    try:
        await message.reply_text(LITE_BLOCK_TEXT)
    except Exception:
        pass
