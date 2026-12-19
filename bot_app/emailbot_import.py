"""استيراد أرقام من بوت الإيميلات (مع قنواته الإجبارية) من داخل البوت فقط.

بلا أي متغيرات في Railway وبلا مفاتيح أو روابط API: التبادل يتم بملف واحد.

الخطوات:
1) في بوت الإيميلات: 📱 الأرقام ← «📤 تصدير لبوت ستارت» ← يرسل ملفاً
   `emailbot_numbers_for_strat.json` يحوي أرقام المالك وجلساتها وكلمات 2FA
   المعروفة، ومعها القنوات الإجبارية المضبوطة في بوت الإيميلات.
2) في هذا البوت (المالك): «📥 استيراد أرقام من بوت الإيميلات» ← أرسل الملف.
3) بعد تحليل الملف يُعرض زرّان لاختيار طريقة الاستيراد:
   - «📥 استيراد مباشر (نفس الجلسة)»: يحفظ جلسة بوت الإيميلات كما هي —
     نفس الجلسة تعمل في البوتين معاً.
   - «🔁 أخذ الجلسة»: لكل رقم، يفتح جلسة تيليجرام جديدة كلياً (مفتاح دخول
     مختلف تماماً عبر qr_login + AcceptLoginTokenRequest، نفس آلية "إنشاء
     جلسة جديدة" في new_session.py)، يطرد منها كل الجلسات الأخرى (ومنها
     جلسة بوت الإيميلات القديمة)، ثم يحفظ الجلسة الجديدة فقط. أبطأ لأنه
     طلب شبكة فعلي لكل حساب (نحو ثانية ونصف بين كل حساب والذي يليه)، لكنه
     يفصل الجلستين تماماً فلا تتشاركان أي مفتاح دخول.

ما يحدث عند الاستيراد (في الطريقتين):
- كل رقم جديد يُضاف لمخزون الرشق فقط (raksh_only): يُستخدم في الرشق ولا يُباع.
- رقم موجود وسليم لا يُمس (تُكمَّل كلمة 2FA إن كانت ناقصة عنده فقط) في
  الاستيراد المباشر؛ في «أخذ الجلسة» تُستبدل جلسته بالجلسة الجديدة دائماً.
- رقم موجود لكن محذوف/منتهي الجلسة تُحدَّث جلسته من الملف (أو من الجلسة
  الجديدة في «أخذ الجلسة»).
- القنوات الإجبارية تُضاف كقنوات إجبارية هنا بعد التأكد أن البوت مشرف فيها
  (نفس شرط إضافتها يدوياً، حتى لا يُقفل الأعضاء بقناة لا يستطيع البوت فحصها).

«أخذ الجلسة» يتطلب TELEGRAM_API_ID و TELEGRAM_API_HASH مضبوطَين (نفس
المتطلب الذي تعتمده new_session.py)؛ وفي حساب بكلمة 2FA مجهولة لا تُنشأ
جلسة جديدة فوراً، بل تُطرَد الجلسات الأخرى وتُجدوَل مهلة تيليجرام الرسمية
(نحو أسبوع)، ثم تكتمل تلقائياً — تماماً كما في «إنشاء جلسة جديدة».
"""

import asyncio
import json
import logging
import re

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes
from telethon.sessions import StringSession

from . import shared as _shared
from .database import db_conn
from .new_session import create_fresh_session

globals().update({key: value for key, value in vars(_shared).items() if not key.startswith("__")})

_log = logging.getLogger(__name__)

# ملف مُحلَّل بانتظار اختيار المالك لطريقة الاستيراد (مباشر/أخذ الجلسة).
# بالذاكرة فقط (ليس بقاعدة البيانات): مالك واحد لكل بوت، ويُستهلك بضغطة واحدة.
_PENDING_IMPORTS: dict = {}

EMAILBOT_IMPORT_STATE = "os_await_emailbot_numbers"
EXPORT_FORMAT = "emailbot-numbers-v1"
MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_NUMBERS = 5000
MAX_CHANNELS = 30
_PHONE_RE = re.compile(r"\+\d{5,15}")
_USERNAME_RE = re.compile(r"@?([A-Za-z][A-Za-z0-9_]{4,31})")
_PRIVATE_ID_RE = re.compile(r"-100\d{6,}")
_PRIVATE_LINK_RE = re.compile(
    r"https?://t\.me/(?:\+[A-Za-z0-9_-]+|joinchat/[A-Za-z0-9_-]+)", re.IGNORECASE
)


# ───────────────────────── القوائم ─────────────────────────
def add_anything_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📥 استيراد أرقام من بوت الإيميلات", callback_data="os:import_emailbot")],
        [InlineKeyboardButton("🎟 إنشاء كود نقاط", callback_data="os:create_promo")],
        [InlineKeyboardButton("🎫 إنشاء كود شراء رقم", callback_data="os:create_num_code")],
        [InlineKeyboardButton("📺 إضافة قناة إجبارية", callback_data="os:manage_channels")],
        [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")],
    ])


async def show_add_anything(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    context.user_data["state"] = "main_menu"
    await query.edit_message_text("➕ *إضافة*\n\nاختر ما تريد إضافته:", parse_mode="Markdown",
                                  reply_markup=add_anything_markup())


async def prompt_import(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    context.user_data["state"] = EMAILBOT_IMPORT_STATE
    await query.edit_message_text(
        "📥 *استيراد أرقام من بوت الإيميلات*\n\n"
        "1️⃣ في بوت الإيميلات: 📱 الأرقام ← «📤 تصدير لبوت ستارت».\n"
        "2️⃣ أرسل لي هنا الملف `emailbot_numbers_for_strat.json` كما هو.\n\n"
        "• تُضاف الأرقام لمخزون الرشق (للرشق فقط، لا تُباع).\n"
        "• تأتي معها القنوات الإجبارية وتُضاف بعد التأكد أن البوت مشرف فيها.\n"
        "• لا حاجة لأي متغيرات في Railway.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 إلغاء", callback_data="main_menu")]]),
    )


# ───────────────────────── التحليل ─────────────────────────
def _normalize_phone(value) -> str:
    digits = re.sub(r"[^0-9]", "", str(value or ""))
    if digits.startswith("00"):
        digits = digits[2:]
    return f"+{digits}" if digits else ""


def parse_export(raw: bytes):
    """يعيد (payload, خطأ). الخطأ نص عربي أو سلسلة فارغة."""
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except Exception:
        return None, "الملف ليس JSON صالحاً. أرسل الملف الذي صدّره بوت الإيميلات دون تعديل."
    if not isinstance(data, dict) or data.get("format") != EXPORT_FORMAT:
        return None, "هذا ليس ملف تصدير بوت الإيميلات. استخدم «📤 تصدير لبوت ستارت» هناك."
    if not isinstance(data.get("numbers"), list):
        return None, "الملف لا يحوي قائمة أرقام."
    return data, ""


def clean_numbers(items: list):
    """يعيد (الصالح [(phone, session, twofa)], المرفوض [(نص, سبب)])."""
    good, bad, seen = [], [], set()
    for item in items[:MAX_NUMBERS]:
        if not isinstance(item, dict):
            bad.append(("؟", "سجل غير صالح"))
            continue
        phone = _normalize_phone(item.get("phone"))
        session = str(item.get("session") or "").strip()
        twofa = str(item.get("twofa") or "").strip()
        if not _PHONE_RE.fullmatch(phone):
            bad.append((str(item.get("phone") or "؟")[:20], "رقم هاتف غير صالح"))
            continue
        if not session:
            bad.append((phone, "لا توجد جلسة"))
            continue
        try:
            StringSession(session)
        except Exception:
            bad.append((phone, "الجلسة غير صالحة"))
            continue
        if phone in seen:
            continue
        seen.add(phone)
        good.append((phone, session, twofa))
    if len(items) > MAX_NUMBERS:
        bad.append(("…", f"تم تجاهل ما بعد أول {MAX_NUMBERS} رقم"))
    return good, bad


# ───────────────────────── الأرقام ─────────────────────────
def import_numbers_sync(good: list) -> dict:
    result = {"added": 0, "revived": 0, "existing": 0, "twofa_filled": 0, "failed": []}
    for phone, session, twofa in good:
        try:
            with db_conn() as c:
                row = c.execute(
                    "SELECT id, session_string, deleted_at, last_authorized, twofa_password "
                    "FROM number_stock WHERE phone_number=%s",
                    (phone,),
                ).fetchone()
                if not row:
                    c.execute(
                        "INSERT INTO number_stock "
                        "(phone_number, session_string, twofa_password, source_type, "
                        "raksh_only, forced_ref_excluded) "
                        "VALUES (%s,%s,%s,'raksh',TRUE,FALSE)",
                        (phone, session, twofa or None),
                    )
                    result["added"] += 1
                    continue
                dead = (
                    row.get("deleted_at") is not None
                    or row.get("last_authorized") is False
                    or not str(row.get("session_string") or "").strip()
                )
                if dead:
                    c.execute(
                        "UPDATE number_stock SET session_string=%s, deleted_at=NULL, "
                        "last_authorized=NULL, session_expired_at=NULL, raksh_excluded=FALSE, "
                        "twofa_password=COALESCE(NULLIF(twofa_password,''), %s) "
                        "WHERE id=%s",
                        (session, twofa or None, row["id"]),
                    )
                    result["revived"] += 1
                    continue
                result["existing"] += 1
                if twofa and not str(row.get("twofa_password") or "").strip():
                    c.execute(
                        "UPDATE number_stock SET twofa_password=%s WHERE id=%s", (twofa, row["id"])
                    )
                    result["twofa_filled"] += 1
        except Exception as exc:
            _log.exception("استيراد الرقم %s فشل", phone)
            result["failed"].append((phone, f"خطأ قاعدة بيانات ({type(exc).__name__})"))
    return result


# ───────────────────────── القنوات الإجبارية ─────────────────────────
async def import_channels(bot, channels) -> list:
    """يضيف قنوات بوت الإيميلات كقنوات إجبارية هنا. يعيد أسطر تقرير."""
    lines = []
    if not isinstance(channels, list) or not channels:
        return ["ℹ️ لا توجد قنوات إجبارية في الملف."]
    for item in channels[:MAX_CHANNELS]:
        if not isinstance(item, dict):
            continue
        raw_channel = str(item.get("channel") or "").strip()
        link = str(item.get("link") or "").strip()
        chat_id = None
        match = _USERNAME_RE.fullmatch(raw_channel)
        if match:
            key = match.group(1)
            label = f"@{key}"
            target = label
        elif _PRIVATE_ID_RE.fullmatch(raw_channel):
            if not _PRIVATE_LINK_RE.fullmatch(link):
                lines.append(f"⏭ {raw_channel}: قناة خاصة بلا رابط دعوة صالح — تُضاف يدوياً")
                continue
            chat_id = int(raw_channel)
            key = link
            label = link
            target = chat_id
        else:
            lines.append(f"⏭ {raw_channel or '؟'}: صيغة قناة غير مدعومة")
            continue
        try:
            with db_conn() as c:
                existing = c.execute(
                    "SELECT active FROM mandatory_channels WHERE channel_username=%s", (key,)
                ).fetchone()
            if existing and existing.get("active"):
                lines.append(f"ℹ️ {label}: مضافة مسبقاً")
                continue
            try:
                me = await bot.get_chat_member(target, bot.id)
                is_admin = me.status in ("administrator", "creator")
            except Exception:
                lines.append(f"❌ {label}: البوت ليس عضواً/مشرفاً فيها أو غير موجودة")
                continue
            if not is_admin:
                lines.append(f"❌ {label}: البوت فيها لكنه ليس مشرفاً — ارفعه مشرفاً ثم أعد الاستيراد")
                continue
            with db_conn() as c:
                if chat_id is None:
                    c.execute(
                        "INSERT INTO mandatory_channels "
                        "(channel_username,funding_type,active,owner_adds,activated_at) "
                        "VALUES (%s,'mandatory',1,1,NOW()) "
                        "ON CONFLICT (channel_username) DO UPDATE SET active=1, "
                        "funding_type='mandatory', "
                        "owner_adds=COALESCE(mandatory_channels.owner_adds,0)+1, activated_at=NOW()",
                        (key,),
                    )
                else:
                    c.execute(
                        "INSERT INTO mandatory_channels "
                        "(channel_username,funding_type,active,owner_adds,activated_at,chat_id) "
                        "VALUES (%s,'mandatory',1,1,NOW(),%s) "
                        "ON CONFLICT (channel_username) DO UPDATE SET active=1, "
                        "funding_type='mandatory', chat_id=EXCLUDED.chat_id, "
                        "owner_adds=COALESCE(mandatory_channels.owner_adds,0)+1, activated_at=NOW()",
                        (key, chat_id),
                    )
            lines.append(f"✅ {label}: أُضيفت كقناة إجبارية")
        except Exception as exc:
            _log.exception("استيراد القناة %s فشل", raw_channel)
            lines.append(f"❌ {label}: خطأ ({type(exc).__name__})")
    return lines


# ───────────────────────── استقبال الملف ─────────────────────────
def build_report(result: dict, bad: list, channel_lines: list) -> str:
    out = [
        "📥 نتيجة الاستيراد من بوت الإيميلات",
        "",
        f"✅ أرقام جديدة (للرشق فقط): {result['added']:,}",
        f"♻️ جلسات مُحدَّثة (كانت محذوفة/منتهية): {result['revived']:,}",
        f"⏭ موجودة وسليمة (لم تُمس): {result['existing']:,}",
    ]
    if result["twofa_filled"]:
        out.append(f"🔐 كلمات 2FA أُكمِلت: {result['twofa_filled']:,}")
    rejected = list(bad) + list(result["failed"])
    if rejected:
        out.append(f"❌ مرفوضة: {len(rejected):,}")
        for phone, reason in rejected[:15]:
            out.append(f"   • {phone}: {reason}")
        if len(rejected) > 15:
            out.append(f"   … و{len(rejected) - 15} أخرى")
    out += ["", "📺 القنوات الإجبارية:"] + channel_lines
    return "\n".join(out)[:3900]


async def handle_import_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    document = message.document
    back = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")]])
    if document.file_size and document.file_size > MAX_FILE_BYTES:
        await message.reply_text("⚠️ الملف أكبر من الحد المسموح (15MB).", reply_markup=back)
        return
    progress = await message.reply_text("⏳ جارٍ قراءة الملف وتحليل الأرقام…")
    try:
        telegram_file = await context.bot.get_file(document.file_id)
        raw = bytes(await telegram_file.download_as_bytearray())
    except Exception:
        _log.exception("تعذر تنزيل ملف الاستيراد")
        await progress.edit_text("❌ تعذر تنزيل الملف. أعد إرساله.")
        return
    data, error = parse_export(raw)
    if error:
        await progress.edit_text(f"❌ {error}\n\nأرسل الملف الصحيح، أو اضغط إلغاء.", reply_markup=back)
        return
    good, bad = clean_numbers(data["numbers"])
    channels = data.get("forced_channels")
    context.user_data["state"] = "main_menu"

    if not good:
        channel_lines = await import_channels(context.bot, channels)
        result = {"added": 0, "revived": 0, "existing": 0, "twofa_filled": 0, "failed": []}
        await progress.edit_text(build_report(result, bad, channel_lines), reply_markup=back)
        return

    owner_user_id = message.from_user.id
    _PENDING_IMPORTS[owner_user_id] = {"good": good, "bad": bad, "channels": channels}
    await progress.edit_text(
        f"📄 تم تحليل الملف: *{len(good):,}* رقم صالح"
        + (f"، *{len(bad):,}* مرفوض" if bad else "")
        + ".\n\n"
        "اختر طريقة الاستيراد:\n\n"
        "📥 *استيراد مباشر* — يحفظ جلسة بوت الإيميلات كما هي. نفس الجلسة "
        "تعمل في البوتين معاً.\n\n"
        "🔁 *أخذ الجلسة* — يفتح لكل رقم جلسة تيليجرام جديدة كلياً (مختلفة "
        "تماماً عن جلسة بوت الإيميلات)، يطرد كل الجلسات الأخرى منها، ثم يحفظ "
        "الجلسة الجديدة فقط. أبطأ (اتصال فعلي بتيليجرام لكل حساب) لكنه يفصل "
        "الجلستين تماماً.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔁 أخذ الجلسة", callback_data="os:emailbot_import:fresh")],
            [InlineKeyboardButton("📥 استيراد مباشر (نفس الجلسة)", callback_data="os:emailbot_import:direct")],
            [InlineKeyboardButton("🔙 إلغاء", callback_data="main_menu")],
        ]),
    )


async def _mark_raksh_only(phone: str) -> None:
    """يفرض raksh_only=TRUE على الرقم بعد تدويره، بصرف النظر عن المسار الذي
    سجّله في المخزون (create_fresh_session لا يضبط هذا العلم بنفسه)."""
    if not phone:
        return
    try:
        with db_conn() as c:
            c.execute(
                "UPDATE number_stock SET raksh_only=TRUE, raksh_excluded=FALSE, "
                "source_type='raksh' WHERE phone_number=%s",
                (phone,),
            )
    except Exception:
        _log.exception("تعذر وسم الرقم %s بـ raksh_only بعد أخذ الجلسة", phone)


async def run_fresh_import(bot, owner_user_id: int, good: list) -> dict:
    """لكل (phone, session, twofa): يفتح جلسة تيليجرام جديدة كلياً بدل حفظ
    جلسة بوت الإيميلات نفسها، ثم يسجّلها في مخزون الرشق (راجع create_fresh_session
    في new_session.py لتفاصيل المسارات الثلاثة حسب حالة 2FA)."""
    result = {"added": 0, "pending": 0, "failed": []}
    for phone, session, twofa in good:
        try:
            outcome = await create_fresh_session(
                session,
                notify_bot=bot,
                notify_chat_id=owner_user_id,
                known_2fa_password=twofa or None,
            )
        except Exception as exc:
            _log.exception("أخذ الجلسة فشل للرقم %s", phone)
            result["failed"].append((phone, f"خطأ غير متوقع ({type(exc).__name__})"))
            continue
        status = outcome.get("status")
        resolved_phone = outcome.get("phone") or phone
        if status == "success_secured":
            await _mark_raksh_only(resolved_phone)
            result["added"] += 1
        elif status == "pending_2fa_reset":
            await _mark_raksh_only(resolved_phone)
            result["pending"] += 1
        else:
            result["failed"].append((phone, outcome.get("msg") or status or "فشل غير معروف"))
        # فاصل بسيط بين كل حساب والذي يليه لتفادي ضغط متتالٍ على تيليجرام.
        await asyncio.sleep(1.5)
    return result


def build_fresh_report(result: dict, bad: list, channel_lines: list) -> str:
    out = [
        "📥 نتيجة «أخذ الجلسة» من بوت الإيميلات",
        "",
        f"✅ جلسات جديدة ومختلفة كلياً، جاهزة للرشق: {result['added']:,}",
    ]
    if result["pending"]:
        out.append(
            f"⏳ بانتظار مهلة تيليجرام الرسمية لإعادة تعيين 2FA (نحو أسبوع): "
            f"{result['pending']:,} — ستُستكمل تلقائياً دون تدخل"
        )
    rejected = list(bad) + list(result["failed"])
    if rejected:
        out.append(f"❌ مرفوضة/فشلت: {len(rejected):,}")
        for phone, reason in rejected[:15]:
            out.append(f"   • {phone}: {reason}")
        if len(rejected) > 15:
            out.append(f"   … و{len(rejected) - 15} أخرى")
    out += ["", "📺 القنوات الإجبارية:"] + channel_lines
    return "\n".join(out)[:3900]


async def handle_emailbot_import_choice(update: Update, context: ContextTypes.DEFAULT_TYPE, q, data: str, user, is_own: bool) -> bool:
    if not is_own or not data.startswith("os:emailbot_import:"):
        return False
    mode = data.rsplit(":", 1)[-1]
    back = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")]])
    pending = _PENDING_IMPORTS.pop(user.id, None)
    if not pending:
        await q.edit_message_text("⚠️ انتهت صلاحية هذا الطلب (أو استُهلك مسبقاً). أعد إرسال الملف.", reply_markup=back)
        return True

    good, bad, channels = pending["good"], pending["bad"], pending["channels"]

    if mode == "direct":
        await q.edit_message_text("⏳ جارٍ الاستيراد المباشر…")
        result = await asyncio.to_thread(import_numbers_sync, good)
        channel_lines = await import_channels(context.bot, channels)
        await q.edit_message_text(build_report(result, bad, channel_lines), reply_markup=back)
        return True

    if mode == "fresh":
        await q.edit_message_text(
            f"⏳ جارٍ أخذ جلسة جديدة مختلفة كلياً لكل رقم ({len(good):,})…\n"
            "هذا أبطأ من الاستيراد المباشر لأنه اتصال فعلي بتيليجرام لكل حساب "
            "على حدة (نحو ثانية ونصف بين كل حساب والذي يليه)."
        )
        result = await run_fresh_import(context.bot, user.id, good)
        channel_lines = await import_channels(context.bot, channels)
        await q.edit_message_text(build_fresh_report(result, bad, channel_lines), reply_markup=back)
        return True

    return False
