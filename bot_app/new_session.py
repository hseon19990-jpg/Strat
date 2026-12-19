"""
ميزة مستقلة: "إنشاء جلسة جديدة وتأمين الحساب"
──────────────────────────────────────────
المالك يرسل ملف/نص جلسة (قد يحتوي حساباً واحداً أو عدة حسابات دفعة واحدة:
.session، .json، .txt بعدة أسطر، أو قائمة JSON)، والبوت يفتح *كل* حساب فيه
على حدة (_extract_all_session_candidates)، ولكل حساب يحسم المسار حسب حالة
2FA عليه (GetPasswordRequest — فحص فقط، لا يُغيّر شيئاً قبل أن يُحسم المسار):

  1) بلا 2FA إطلاقاً (حساب غير مؤمَّن):
     يفتح جلسة جديدة فارغة (qr_login + AcceptLoginTokenRequest من الجلسة
     القديمة — نفس آلية "ربط جهاز جديد" الرسمية)، يضبط عليها كلمة 2FA
     الثابتة (محمد)، ثم يطرد كل الجلسات الأخرى (بما فيها القديمة) عبر
     ResetAuthorizationsRequest، ويُسجّل الحساب في مخزون الأرقام.

  2) 2FA موجود وكلمته معروفة (محفوظة بالمخزون أو الكلمة الثابتة نفسها،
     ويُتحقَّق منها فعلياً دون أي تعديل قبل الاعتماد عليها):
     نفس تدوير الجلسة أعلاه، مع تسجيل الدخول بالكلمة المعروفة حين يطلبها
     تيليجرام، ثم توحيد كلمة 2FA إلى الكلمة الثابتة إن لم تكن هي أصلاً.

  3) 2FA موجود وكلمته مجهولة (غير مكتوبة بالملف ولا محفوظة):
     لا تُنشأ أي جلسة جديدة الآن ولا تُمس كلمة المرور إطلاقاً — فقط تُطرَد
     كل الجلسات الأخرى فوراً (تبقى الجلسة الحالية وحدها)، ويُسجَّل الحساب في
     المخزون، وتُجدوَل مهلة تيليجرام الرسمية لإعادة تعيين 2FA (نحو أسبوع).
     المهمة الدورية check_twofa_reset_job في security.py تتولى، بعد انتهاء
     المهلة، إكمال التعيين تلقائياً: تضبط 2FA=الكلمة الثابتة، ثم تُنشئ جلسة
     ثانية نظيفة وتُلغي هذه الجلسة المؤقتة — دون أي تدخل يدوي.

لو رفض تيليجرام طرد الجلسات لأن الجلسة "جديدة جداً"، تُعاد المحاولة تلقائياً
في الخلفية كل بضع دقائق حتى تنجح (المسارين 1 و2).

الكشف التلقائي (auto_clone_session_entry) يطبّق نفس المنطق الثلاثي على أي
رسالة من المالك (نص أو ملف) تحتوي جلسة، دون أي زر أو قائمة.
"""
import asyncio
import base64
import io as _io
import json as _json
import logging
import os as _os
import socket as _socket
import sqlite3 as _sq3
import struct
import tempfile

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ApplicationHandlerStop, ContextTypes
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.functions.auth import AcceptLoginTokenRequest, ResetAuthorizationsRequest
from telethon.tl.functions.account import GetPasswordRequest
from telethon.errors import SessionPasswordNeededError

from .shared import (
    OWNER_ID, TELEGRAM_API_ID, TELEGRAM_API_HASH,
    pyrogram_json_to_telethon, _maybe_convert_session,
    send_failure_report_file,
)
from .database import db_conn
from .security import verify_current_2fa_password, OWNER_FIXED_2FA_PASSWORD, _schedule_twofa_reset
import re as _re2

logger = logging.getLogger(__name__)

# خريطة مراكز بيانات تيليجرام الاحتياطية (نفس القيم المستخدمة بباقي المشروع)
_TG_DC = {
    1: ("149.154.175.53", 443),
    2: ("149.154.167.51", 443),
    3: ("149.154.175.100", 443),
    4: ("149.154.167.91", 443),
    5: ("91.108.56.130", 443),
}

NEW_SESSION_STATE = "os_await_new_session_file"
NEW_SESSION_CALLBACK = "os:new_session_no2fa"


def _extract_session_string(raw_bytes: bytes, fname: str):
    """يستخرج session_string من ملف .session (SQLite) أو .json. يُرجع (session_string, الصيغة) أو (None, None)."""
    fname_l = (fname or "").lower()

    if fname_l.endswith(".txt"):
        try:
            raw_text = raw_bytes.decode("utf-8-sig", errors="ignore").strip()
            # ملف نصي قد يحتوي الجلسة مباشرة، أو JSON داخل .txt
            if raw_text.startswith("{") or raw_text.startswith("["):
                try:
                    data = _json.loads(raw_text)
                    if isinstance(data, str):
                        return data.strip(), "TXT/JSON"
                    if isinstance(data, dict):
                        raw_s = (data.get("session_string") or data.get("session") or "").strip()
                        if raw_s:
                            return raw_s, "TXT/JSON"
                    if isinstance(data, list) and data and isinstance(data[0], str):
                        return data[0].strip(), "TXT/JSON"
                    if isinstance(data, dict) and "dc_id" in data and "auth_key" in data:
                        converted = pyrogram_json_to_telethon(data)
                        if converted:
                            return converted, "TXT/Pyrogram-JSON"
                except Exception:
                    pass
            # أول سطر غير فارغ: قد يكون StringSession خام، hex:dc، أو Pyrogram —
            # يُوحَّد لصيغة Telethon StringSession صالحة قبل إرجاعه.
            for line in raw_text.splitlines():
                candidate = line.strip()
                if candidate and len(candidate) > 100:
                    normalized = _normalize_session_candidate(candidate)
                    return (normalized or candidate), "TXT/StringSession"
        except Exception as e:
            logger.debug("new_session: تعذّر تحليل TXT (%s): %s", fname, e)
        return None, None

    if fname_l.endswith(".json"):
        try:
            data = _json.loads(raw_bytes.decode("utf-8"))
            if isinstance(data, str):
                return data.strip(), "JSON/String"
            if isinstance(data, dict):
                raw_s = (data.get("session_string") or data.get("session") or "").strip()
                if raw_s:
                    return raw_s, "JSON"
                if "dc_id" in data and "auth_key" in data:
                    converted = pyrogram_json_to_telethon(data)
                    if converted:
                        return converted, "JSON/Pyrogram"
            if isinstance(data, list) and data and isinstance(data[0], str):
                return data[0].strip(), "JSON/List"
        except Exception as e:
            logger.debug("new_session: تعذّر تحليل JSON (%s): %s", fname, e)
        return None, None

    # .session بصيغة SQLite — يدعم Telethon و Pyrogram
    tf_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".session", delete=False) as tf:
            tf.write(raw_bytes)
            tf_path = tf.name
        conn = _sq3.connect(tf_path)
        conn.row_factory = _sq3.Row
        cur = conn.cursor()

        # Telethon: dc_id, server_address, port, auth_key
        try:
            row = cur.execute(
                "SELECT dc_id, server_address, port, auth_key FROM sessions LIMIT 1"
            ).fetchone()
            if row and row["auth_key"] and len(bytes(row["auth_key"])) == 256:
                dc_id = int(row["dc_id"])
                auth_key = bytes(row["auth_key"])
                try:
                    srv_ip = _socket.inet_aton(row["server_address"])
                    srv_port = int(row["port"])
                except Exception:
                    srv_ip_str, srv_port = _TG_DC.get(dc_id, ("149.154.167.51", 443))
                    srv_ip = _socket.inet_aton(srv_ip_str)
                packed = struct.pack(">B4sH256s", dc_id, srv_ip, srv_port, auth_key)
                conn.close()
                return "1" + base64.urlsafe_b64encode(packed).decode("ascii"), "Telethon"
        except _sq3.OperationalError:
            pass

        # Pyrogram: dc_id, auth_key فقط (بدون عنوان خادم)
        try:
            row = cur.execute("SELECT dc_id, auth_key FROM sessions LIMIT 1").fetchone()
            if row and row["auth_key"] and len(bytes(row["auth_key"])) == 256:
                dc_id = int(row["dc_id"])
                auth_key = bytes(row["auth_key"])
                ip_str, port_dc = _TG_DC.get(dc_id, ("149.154.167.51", 443))
                packed = struct.pack(">B4sH256s", dc_id, _socket.inet_aton(ip_str), port_dc, auth_key)
                conn.close()
                return "1" + base64.urlsafe_b64encode(packed).decode("ascii"), "Pyrogram"
        except _sq3.OperationalError:
            pass

        conn.close()
    except Exception as e:
        logger.debug("new_session: تعذّر قراءة %s كقاعدة SQLite: %s", fname, e)
    finally:
        if tf_path:
            try:
                _os.unlink(tf_path)
            except Exception:
                pass
    return None, None


def _normalize_session_candidate(raw: str):
    """يوحّد أي صيغة جلسة محتملة (hex:dc، Pyrogram JSON، Pyrogram string، أو
    Telethon StringSession خام) إلى Telethon StringSession صالح — نفس التحويل
    المستخدَم في مسارات الاستيراد الأخرى (/import_hex، /import_session، ...).
    يُرجع None إن تعذّر التعرّف على الصيغة أو فشل التحويل."""
    s = (raw or "").strip()
    if not s:
        return None
    # ── صيغة hex:dc (auth_key_hex:dc_id) — سطر واحد بلا مسافات ──
    if ":" in s and " " not in s:
        hex_part, _, dc_part = s.rpartition(":")
        compact_hex = "".join(hex_part.split())
        dc_part = dc_part.strip()
        if dc_part in {"1", "2", "3", "4", "5"} and _re2.fullmatch(r"[0-9a-fA-F]{512}", compact_hex):
            converted = pyrogram_json_to_telethon({"dc_id": int(dc_part), "auth_key": compact_hex})
            if converted:
                return converted
            return None
    # ── Telethon خام، أو Pyrogram (JSON/نصي) يُحوَّل تلقائياً ──
    converted = _maybe_convert_session(s)
    return converted or None


def _parse_json_session(raw_text: str):
    """يحاول استخراج session_string من نص JSON (كائن أو نص أو قائمة)."""
    try:
        data = _json.loads(raw_text)
    except Exception:
        return None
    candidate = None
    if isinstance(data, str):
        candidate = data.strip() or None
    elif isinstance(data, dict):
        raw_s = (data.get("session_string") or data.get("session") or "").strip()
        if raw_s:
            candidate = raw_s
        elif "dc_id" in data and "auth_key" in data:
            # Pyrogram JSON خام (dc_id + auth_key) بلا غلاف session/session_string.
            return pyrogram_json_to_telethon(data)
    elif isinstance(data, list) and data and isinstance(data[0], str):
        candidate = data[0].strip() or None
    if not candidate:
        return None
    return _normalize_session_candidate(candidate) or candidate


def _parse_sqlite_session(raw_bytes: bytes):
    """يحاول فتح raw_bytes كقاعدة SQLite لجلسة Telethon أو Pyrogram."""
    tf_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".session", delete=False) as tf:
            tf.write(raw_bytes)
            tf_path = tf.name
        conn = _sq3.connect(tf_path)
        conn.row_factory = _sq3.Row
        cur = conn.cursor()

        try:
            row = cur.execute(
                "SELECT dc_id, server_address, port, auth_key FROM sessions LIMIT 1"
            ).fetchone()
            if row and row["auth_key"] and len(bytes(row["auth_key"])) == 256:
                dc_id = int(row["dc_id"])
                auth_key = bytes(row["auth_key"])
                try:
                    srv_ip = _socket.inet_aton(row["server_address"])
                    srv_port = int(row["port"])
                except Exception:
                    srv_ip_str, srv_port = _TG_DC.get(dc_id, ("149.154.167.51", 443))
                    srv_ip = _socket.inet_aton(srv_ip_str)
                packed = struct.pack(">B4sH256s", dc_id, srv_ip, srv_port, auth_key)
                conn.close()
                return "1" + base64.urlsafe_b64encode(packed).decode("ascii")
        except _sq3.OperationalError:
            pass

        try:
            row = cur.execute("SELECT dc_id, auth_key FROM sessions LIMIT 1").fetchone()
            if row and row["auth_key"] and len(bytes(row["auth_key"])) == 256:
                dc_id = int(row["dc_id"])
                auth_key = bytes(row["auth_key"])
                ip_str, port_dc = _TG_DC.get(dc_id, ("149.154.167.51", 443))
                packed = struct.pack(">B4sH256s", dc_id, _socket.inet_aton(ip_str), port_dc, auth_key)
                conn.close()
                return "1" + base64.urlsafe_b64encode(packed).decode("ascii")
        except _sq3.OperationalError:
            pass

        conn.close()
    except Exception as e:
        logger.debug("new_session: تعذّر قراءة الملف كقاعدة SQLite: %s", e)
    finally:
        if tf_path:
            try:
                _os.unlink(tf_path)
            except Exception:
                pass
    return None


def _parse_plain_token(raw_text: str):
    """يبحث عن أول سطر طويل بلا مسافات يُحتمل أنه جلسة (Telethon خام، hex:dc،
    أو Pyrogram)، ويُعيده بعد توحيده لصيغة Telethon StringSession صالحة."""
    for line in (raw_text or "").splitlines():
        candidate = line.strip()
        if candidate and " " not in candidate and len(candidate) > 100:
            normalized = _normalize_session_candidate(candidate)
            return normalized or candidate
    return None


def _extract_session_string_any(raw_bytes: bytes, fname: str = ""):
    """
    يحاول استخراج session_string من أي ملف بغض النظر عن امتداده:
    JSON ثم SQLite (.session) ثم نص خام (StringSession). يُرجع (session_string, الصيغة) أو (None, None).
    """
    try:
        raw_text = raw_bytes.decode("utf-8-sig", errors="ignore").strip()
    except Exception:
        raw_text = ""

    if raw_text.startswith("{") or raw_text.startswith("["):
        s = _parse_json_session(raw_text)
        if s:
            return s, "JSON"

    s = _parse_sqlite_session(raw_bytes)
    if s:
        return s, "Session-DB"

    s = _parse_plain_token(raw_text)
    if s:
        return s, "StringSession"

    return None, None


def _extract_all_session_candidates(raw_bytes: bytes, fname: str = ""):
    """
    يستخرج *كل* الجلسات المحتملة من ملف قد يحتوي أكثر من حساب (مثال:
    ملف فيه 9 حسابات، كل حساب بسطر منفصل، أو قائمة JSON). الدالة القديمة
    _extract_session_string كانت تأخذ أول تطابق فقط وتتجاهل الباقي — وهذا
    كان سبب خلط الحسابات حين يرفع المالك ملفاً متعدد الحسابات.
    يُرجع قائمة [(session_string, الصيغة), ...] بلا تكرار، بنفس ترتيب ظهورها.
    """
    fname_l = (fname or "").lower()
    results = []
    seen = set()

    def _add(raw_candidate, fmt):
        candidate = (raw_candidate or "").strip()
        if not candidate:
            return
        normalized = _normalize_session_candidate(candidate) or candidate
        if normalized not in seen:
            seen.add(normalized)
            results.append((normalized, fmt))

    def _consume_json_value(data, fmt):
        if isinstance(data, str):
            _add(data, fmt)
        elif isinstance(data, list):
            for item in data:
                if isinstance(item, str):
                    _add(item, fmt)
                elif isinstance(item, dict):
                    s = item.get("session_string") or item.get("session")
                    if s:
                        _add(s, fmt)
                    elif "dc_id" in item and "auth_key" in item:
                        converted = pyrogram_json_to_telethon(item)
                        if converted:
                            _add(converted, fmt + "-Pyrogram")
        elif isinstance(data, dict):
            s = data.get("session_string") or data.get("session")
            if s:
                _add(s, fmt)
            elif "dc_id" in data and "auth_key" in data:
                converted = pyrogram_json_to_telethon(data)
                if converted:
                    _add(converted, fmt + "-Pyrogram")

    # ملفات .session (SQLite) تحمل حساباً واحداً فقط دوماً — نتجنب فك تشفيرها
    # كنص حتى لا نلتقط بيانات ثنائية عشوائية كأسطر طويلة.
    if not fname_l.endswith(".session"):
        try:
            raw_text = raw_bytes.decode("utf-8-sig", errors="ignore").strip()
        except Exception:
            raw_text = ""

        if raw_text.startswith("{") or raw_text.startswith("["):
            try:
                data = _json.loads(raw_text)
                _consume_json_value(data, "JSON")
            except Exception:
                pass

        for line in raw_text.splitlines():
            candidate = line.strip()
            if (
                candidate
                and len(candidate) > 100
                and not candidate.startswith("{")
                and not candidate.startswith("[")
            ):
                _add(candidate, "TXT/StringSession")

    if not results:
        single, fmt = _extract_session_string(raw_bytes, fname)
        if single:
            _add(single, fmt or "Session-DB")

    return results


def _is_text_session_candidate(text: str) -> bool:
    """فحص رخيص (بدون أي اتصال شبكة) لمعرفة هل نص رسالة عادية يُحتمل أنه جلسة،
    لتفادي محاولة الاتصال بتيليجرام على كل رسالة نصية عادية يرسلها المالك."""
    text = (text or "").strip()
    if not text:
        return False
    if text.startswith("{") or text.startswith("["):
        return _parse_json_session(text) is not None
    return _parse_plain_token(text) is not None


async def _import_cloned_session_to_stock(phone: str, session_string: str, twofa_password: str | None = None) -> int:
    """يحفظ الجلسة الجديدة المستنسَخة في مخزون الأرقام (number_stock) — هذا هو
    \"تسجيل الدخول\" الفعلي: الحساب يصبح جزءاً من مخزون البوت فوراً.
    إن مُرِّر twofa_password يُحفظ أيضاً (auto_2fa_enabled=TRUE). يُرجع id الصف
    (مطلوب لجدولة إعادة تعيين 2FA عبر _schedule_twofa_reset)."""
    with db_conn() as c:
        exists = c.execute(
            "SELECT id FROM number_stock WHERE phone_number=%s", (phone,)
        ).fetchone()
        if exists:
            if twofa_password:
                c.execute(
                    "UPDATE number_stock SET session_string=%s, assigned_to=NULL, assigned_at=NULL,"
                    " source_type='auto_clone', forced_ref_excluded=FALSE,"
                    " twofa_password=%s, auto_2fa_enabled=TRUE WHERE phone_number=%s",
                    (session_string, twofa_password, phone),
                )
            else:
                c.execute(
                    "UPDATE number_stock SET session_string=%s, assigned_to=NULL, assigned_at=NULL,"
                    " source_type='auto_clone', forced_ref_excluded=FALSE WHERE phone_number=%s",
                    (session_string, phone),
                )
            return exists["id"]

        if twofa_password:
            row = c.execute(
                "INSERT INTO number_stock "
                "(phone_number, session_string, source_type, forced_ref_excluded, referral_only,"
                " twofa_password, auto_2fa_enabled)"
                " VALUES (%s,%s,'auto_clone',FALSE,FALSE,%s,TRUE) RETURNING id",
                (phone, session_string, twofa_password),
            ).fetchone()
        else:
            row = c.execute(
                "INSERT INTO number_stock "
                "(phone_number, session_string, source_type, forced_ref_excluded, referral_only)"
                " VALUES (%s,%s,'auto_clone',FALSE,FALSE) RETURNING id",
                (phone, session_string),
            ).fetchone()
        return row["id"]


async def maybe_auto_clone_session_from_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """
    الكشف التلقائي: أي رسالة من المالك (نص، كابشن، أو ملف بأي امتداد) تحتوي
    جلسة تيليجرام صالحة → تُنشئ جلسة جديدة بدون 2FA وتسجّلها فوراً في المخزون،
    بدون أي زر أو قائمة أو تأكيد مسبق. يُرجع True إن تعامل مع الرسالة (سواء
    بنجاح أو بخطأ واضح)، و False إن لم يجد أي شيء يشبه جلسة فتستمر الرسالة
    بمسارها الطبيعي في بقية المعالجات.
    """
    user = update.effective_user
    message = update.effective_message
    if not user or user.id != OWNER_ID or not message:
        return False
    # ملف تصدير بوت الإيميلات يحوي جلسات كثيرة: يعالجه مستورد الأرقام لا الكشف التلقائي.
    if context.user_data.get("state") == "os_await_emailbot_numbers":
        return False

    candidate = None
    fname = "session"

    if message.document:
        fname = message.document.file_name or "session"
        raw_bytes = None
        for attempt in range(3):
            try:
                tg_file = await context.bot.get_file(message.document.file_id)
                raw_bytes = await tg_file.download_as_bytearray()
                break
            except Exception:
                if attempt < 2:
                    await asyncio.sleep(1.5)
        if raw_bytes is None:
            return False
        candidate, _fmt = _extract_session_string_any(bytes(raw_bytes), fname)
        if not candidate:
            return False
    else:
        text = message.text or message.caption or ""
        if not _is_text_session_candidate(text):
            return False
        if text.strip().startswith("{") or text.strip().startswith("["):
            candidate = _parse_json_session(text.strip())
        else:
            candidate = _parse_plain_token(text)
        if not candidate:
            return False

    msg = await message.reply_text(
        "⏳ تم اكتشاف جلسة — جاري فحصها وتأمينها تلقائياً...",
        parse_mode=ParseMode.MARKDOWN,
    )

    # create_fresh_session يتولى تسجيل الحساب بمخزون الأرقام بنفسه (بما فيها
    # حالة 2FA المجهول عبر جدولة إعادة التعيين)، فلا حاجة لاستدعاء
    # _import_cloned_session_to_stock هنا مرة أخرى.
    result = await create_fresh_session(candidate, notify_bot=context.bot, notify_chat_id=user.id)
    phone = result.get("phone") or "بدون رقم"
    kick_note = result.get("kick_note", "")

    if result.get("status") == "pending_2fa_reset":
        await msg.edit_text(
            "⏳ *هذا الحساب عليه 2FA بكلمة مجهولة.*\n\n"
            f"📱 الحساب: `{phone}`\n"
            f"{result.get('msg', '')}",
            parse_mode=ParseMode.MARKDOWN,
        )
        return True

    if not result["ok"]:
        await msg.edit_text(
            f"❌ لم أتمكن من إنشاء جلسة جديدة من هذا الإدخال.\n`{result['msg']}`",
            parse_mode=ParseMode.MARKDOWN,
        )
        await send_failure_report_file(
            context.bot, OWNER_ID,
            title="فشل إنشاء جلسة جديدة (كشف تلقائي)",
            lines=[
                f"الملف/المصدر: {fname}",
                f"الرقم المكتشف: {result.get('phone') or '(لم يُعرف)'}",
                f"سبب الفشل: {result['msg']}",
            ],
            caption="📄 تفاصيل فشل إنشاء الجلسة — أرسله لمن يطوّر البوت عند الحاجة",
        )
        return True

    stock_note = (
        "📦 أُضيف الحساب إلى مخزون الأرقام وأُمِّن بكلمة 2FA الثابتة."
        if result.get("phone")
        else "⚠️ لم أتمكن من قراءة رقم الهاتف، لذا لم تُحفظ في المخزون (الجلسة لا تزال صالحة في الملف أدناه)."
    )

    await msg.edit_text(
        "✅ *تم إنشاء جلسة جديدة وتأمينها مباشرة!*\n\n"
        f"📱 الحساب: `{phone}`\n"
        f"{stock_note}\n"
        f"{kick_note}",
        parse_mode=ParseMode.MARKDOWN,
    )

    buf = _io.BytesIO(result["session"].encode("utf-8"))
    buf.name = f"new_session_{(result['phone'] or fname).strip('+')}.txt"
    await context.bot.send_document(chat_id=user.id, document=buf, filename=buf.name)
    return True


async def auto_clone_session_entry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """معالج عالي الأولوية (يُسجَّل في مجموعة مبكرة) يفحص كل رسالة من المالك
    قبل أي معالج آخر؛ إن تعامل مع الرسالة كجلسة يوقف كل المعالجات الأخرى
    حتى لا تصل لقوائم أو حالات أخرى."""
    handled = await maybe_auto_clone_session_from_message(update, context)
    if handled:
        raise ApplicationHandlerStop


async def _retry_kick_other_sessions(session_string: str, phone, notify_bot=None, notify_chat_id=None, max_attempts: int = 30):
    """تيليجرام يرفض طرد الجلسات من جلسة أُنشئت للتو ('too new') لبضع دقائق.
    هذه الحلقة تعيد المحاولة بفاصل متزايد حتى ينجح الطرد، ثم تُبلغ المالك إن
    وُفِّر notify_bot/notify_chat_id."""
    delay = 5
    for attempt in range(max_attempts):
        await asyncio.sleep(delay)
        delay = min(delay + 5, 60)
        try:
            client = TelegramClient(StringSession(session_string), int(TELEGRAM_API_ID), TELEGRAM_API_HASH)
            await client.connect()
            if not await client.is_user_authorized():
                await client.disconnect()
                logger.warning("new_session: retry_kick توقف — الجلسة %s لم تعد مصرَّحة", phone or "?")
                return
            await client(ResetAuthorizationsRequest())
            await client.disconnect()
            logger.info("new_session: retry_kick نجح لحساب %s بعد %s محاولة", phone or "?", attempt + 1)
            if notify_bot and notify_chat_id:
                try:
                    await notify_bot.send_message(
                        chat_id=notify_chat_id,
                        text=f"🔒 تم الآن طرد كل الجلسات الأخرى للحساب `{phone or '?'}` — الجلسة الجديدة أصبحت الوحيدة.",
                        parse_mode=ParseMode.MARKDOWN,
                    )
                except Exception:
                    pass
            return
        except Exception as e:
            e_str = str(e).lower()
            if "too new" in e_str or "cannot be used to reset" in e_str:
                continue
            logger.debug("new_session: retry_kick خطأ غير متوقع لحساب %s: %s", phone or "?", e)
            continue
    logger.warning("new_session: retry_kick استسلم بعد %s محاولة لحساب %s", max_attempts, phone or "?")


async def _is_client_still_authorized(client) -> bool:
    """فحص فعلي (طلب حقيقي للسيرفر) هل العميل لا يزال مُصرَّحاً له. أي خطأ
    أثناء الفحص (اتصال مقطوع، جلسة مُبطلة) يُعامَل كأنه غير مُصرَّح له."""
    try:
        return bool(await asyncio.wait_for(client.is_user_authorized(), timeout=10))
    except Exception:
        return False


async def create_fresh_session(
    old_session_str: str,
    notify_bot=None,
    notify_chat_id=None,
    known_2fa_password: str | None = None,
) -> dict:
    """
    يعالج حساباً واحداً بثلاثة مسارات حسب حالة 2FA عليه (GetPasswordRequest
    فحص فقط، لا يُغيّر شيئاً قبل أن يُحسم المسار):

    1) لا يوجد 2FA إطلاقاً (حساب غير مؤمَّن):
       يُنشئ جلسة جديدة (qr_login تقبلها الجلسة القديمة)، يضبط عليها كلمة
       2FA الثابتة (محمد)، يطرد كل الجلسات الأخرى (بما فيها القديمة)، ويُسجّل
       الحساب في مخزون الأرقام. status="success_secured".

    2) 2FA موجود وكلمته معروفة (known_2fa_password، أو محفوظة بالمخزون، أو
       الكلمة الثابتة نفسها — ويُتحقَّق منها فعلياً بلا تعديل):
       نفس تدوير الجلسة أعلاه، مع تسجيل الدخول بالكلمة المعروفة حين يطلبها
       تيليجرام، ثم توحيد كلمة 2FA إلى الكلمة الثابتة إن لم تكن هي أصلاً.
       status="success_secured" أيضاً (نفس النتيجة النهائية للمالك).

    3) 2FA موجود وكلمته مجهولة (غير مكتوبة بالملف ولا محفوظة):
       لا تُنشأ أي جلسة جديدة الآن ولا تُمس كلمة المرور إطلاقاً. بدلاً من ذلك:
       يُطرَد كل الجلسات الأخرى فوراً بالاعتماد على الجلسة القديمة نفسها
       (تبقى هي الوحيدة المصرَّح لها الآن)، يُسجَّل الحساب في المخزون، وتُجدوَل
       مهلة تيليجرام الرسمية لإعادة تعيين 2FA (نحو أسبوع). بعد انتهاء المهلة
       تتولى المهمة الدورية check_twofa_reset_job في security.py إكمال
       التعيين تلقائياً: تضبط 2FA=الكلمة الثابتة، ثم تُنشئ جلسة ثانية نظيفة
       وتُلغي هذه الجلسة المؤقتة. status="pending_2fa_reset".

    يُرجع dict:
      {"ok": bool, "phone": str|None, "session": str|None, "msg": str,
       "kick_note": str, "status": str}
    status يكون واحداً من: success_secured, pending_2fa_reset, invalid,
    failed_2fa_wrong, failed, error.
    """
    if not (TELEGRAM_API_ID and TELEGRAM_API_HASH):
        return {
            "ok": False, "phone": None, "session": None,
            "msg": "TELEGRAM_API_ID / TELEGRAM_API_HASH غير مضبوطَين.",
            "status": "error",
        }

    old_client = None
    new_client = None
    try:
        old_client = TelegramClient(StringSession(old_session_str), int(TELEGRAM_API_ID), TELEGRAM_API_HASH)
        await asyncio.wait_for(old_client.connect(), timeout=20)
        if not await asyncio.wait_for(old_client.is_user_authorized(), timeout=10):
            return {
                "ok": False, "phone": None, "session": None,
                "msg": "الجلسة المُرسلة منتهية الصلاحية أو غير صالحة.",
                "status": "invalid",
            }

        try:
            me = await asyncio.wait_for(old_client.get_me(), timeout=15)
            phone = "+" + str(getattr(me, "phone", "") or "").lstrip("+")
        except Exception:
            phone = None

        # ── فحص حالة 2FA — فحص فقط، لا يُغيّر شيئاً، يحسم أي من المسارات الثلاثة ──
        has_password = False
        resolved_password = known_2fa_password
        try:
            pwd_state = await asyncio.wait_for(old_client(GetPasswordRequest()), timeout=10)
            has_password = bool(getattr(pwd_state, "has_password", False))
        except Exception:
            has_password = False  # تعذّر التأكد؛ نكمل كأنه بلا 2FA ونترك QR يحسم الأمر لاحقاً

        if has_password and not resolved_password:
            try:
                saved_pwd = None
                if phone:
                    with db_conn() as _c2fa:
                        _row = _c2fa.execute(
                            "SELECT twofa_password FROM number_stock WHERE phone_number=%s", (phone,)
                        ).fetchone()
                    saved_pwd = (_row["twofa_password"] if _row else None) or OWNER_FIXED_2FA_PASSWORD
                else:
                    saved_pwd = OWNER_FIXED_2FA_PASSWORD
                if saved_pwd:
                    verified = await verify_current_2fa_password(old_client, saved_pwd, phone)
                    if verified is True:
                        resolved_password = saved_pwd
            except Exception:
                pass  # يبقى resolved_password = None إن تعذّر التحقق فعلياً

        # ═══ المسار 3: 2FA موجود وكلمته مجهولة — لا نلمس الجلسة أو كلمتها ═══
        if has_password and not resolved_password:
            kick_note = ""
            kicked_ok = False
            try:
                await asyncio.wait_for(old_client(ResetAuthorizationsRequest()), timeout=15)
                kicked_ok = True
                kick_note = "🔒 تم طرد كل الجلسات الأخرى الآن — هذه الجلسة بقيت هي الوحيدة مؤقتاً."
            except Exception as _ke:
                kick_note = f"⚠️ تعذّر طرد الجلسات الأخرى الآن: {str(_ke)[:120]}"
            kick_note = (
                f"{kick_note}\nتم طرد كل الجلسات: {'✅' if kicked_ok else '❌'}\n"
                "تم إلغاء الجلسة الأصلية: ❌ (لم تُلغَ بعد عمداً — ستبقى الجلسة "
                "الحالية نشطة حتى تكتمل مهلة إعادة تعيين 2FA)"
            )

            schedule_note = ""
            if phone:
                try:
                    stock_id = await _import_cloned_session_to_stock(phone, old_session_str)
                    retry_at = await _schedule_twofa_reset(old_client, stock_id)
                    schedule_note = (
                        f"⏳ بدأت مهلة تيليجرام الرسمية لإعادة تعيين 2FA حتى "
                        f"{retry_at.strftime('%Y-%m-%d %H:%M UTC')} — بعدها ستُضبط "
                        "كلمة 2FA تلقائياً على الكلمة الثابتة وتُنشأ جلسة جديدة نظيفة "
                        "وتُلغى هذه الجلسة، دون أي تدخل يدوي."
                    )
                except Exception as _sch_e:
                    schedule_note = f"⚠️ تعذّر بدء مهلة إعادة التعيين: {str(_sch_e)[:120]}"
            else:
                schedule_note = "⚠️ تعذّر معرفة رقم الحساب، فلم تُجدول إعادة التعيين التلقائية."

            return {
                "ok": True,
                "phone": phone,
                "session": None,
                "status": "pending_2fa_reset",
                "msg": f"{kick_note} {schedule_note}".strip(),
                "kick_note": kick_note,
                "kicked_ok": kicked_ok,
                "old_cancelled": False,
            }

        # ═══ المسارات 1 و2: بلا 2FA، أو 2FA بكلمة معروفة — تدوير كامل للجلسة ═══
        new_client = TelegramClient(StringSession(), int(TELEGRAM_API_ID), TELEGRAM_API_HASH)
        await asyncio.wait_for(new_client.connect(), timeout=20)

        # نستخدم qr_login() الرسمية من Telethon بدل ExportLoginTokenRequest
        # اليدوي: هي من تتولى ترحيل مركز البيانات (DC migration) بشكل صحيح
        # وموثّق.
        qr_login = await asyncio.wait_for(new_client.qr_login(), timeout=20)

        await asyncio.wait_for(old_client(AcceptLoginTokenRequest(token=qr_login.token)), timeout=15)

        # ── انتظار التفعيل عبر qr_login.wait() ──────────────────────────
        # نقل الثقة عبر QR token *لا* يتجاوز 2FA دائماً — تماماً كمسح QR
        # بهاتف حقيقي، لو كان على الحساب كلمة مرور ثنائية فسيطلبها تيليجرام
        # من الجلسة الجديدة أيضاً (SessionPasswordNeededError). الكلمة
        # معروفة هنا حتماً (وإلا لكنا في المسار 3 أعلاه) فنستخدمها فقط
        # لإكمال sign_in.
        try:
            await asyncio.wait_for(qr_login.wait(), timeout=45)
        except SessionPasswordNeededError:
            try:
                await asyncio.wait_for(new_client.sign_in(password=resolved_password), timeout=15)
            except Exception as _pw_e:
                return {
                    "ok": False, "phone": phone, "session": None,
                    "status": "failed_2fa_wrong",
                    "msg": f"كلمة 2FA المعروفة لهذا الحساب رُفضت من تيليجرام: {str(_pw_e)[:100]}",
                }
        except asyncio.TimeoutError:
            pass  # نتحقق يدوياً أدناه قبل الاستسلام

        # ── تحقّق فعلي من التفعيل، مع إعادة محاولة قصيرة ────────────────
        # qr_login.wait() يعتمد على وصول تحديث داخلي (UpdateLoginToken) قد
        # يتأخر وصوله عن تيليجرام ببضع ثوانٍ إضافية حتى لو نجح AcceptLoginToken
        # فعلياً بدون أي خطأ. is_user_authorized() نفسه طلب فعلي للسيرفر
        # (وليس فحصاً محلياً فقط)، فنعيد محاولته عدة مرات قبل الحكم بالفشل
        # بدل الاستسلام من أول محاولة.
        authorized = False
        for _auth_attempt in range(6):  # محاولة فورية + 5 إعادات كل 5 ثوانٍ (~25 ثانية إضافية)
            try:
                authorized = bool(await asyncio.wait_for(new_client.is_user_authorized(), timeout=10))
            except Exception:
                authorized = False
            if authorized:
                break
            if _auth_attempt < 5:
                await asyncio.sleep(5)

        if not authorized:
            # فحص فعلي: هل الجلسة الأصلية لا تزال حيّة أم أُلغيت فعلاً رغم
            # فشل تفعيل الجديدة؟ (قد يحدث هذا لو طردتها مهمة خلفية من محاولة
            # سابقة في نفس اللحظة تقريباً)
            _old_alive = await _is_client_still_authorized(old_client)
            return {
                "ok": False, "phone": phone, "session": None,
                "status": "failed",
                "kicked_ok": None,
                "old_cancelled": not _old_alive,
                "msg": (
                    "لم تُفعَّل الجلسة الجديدة بعد قبول التوكن (انتظرنا نحو 25 ثانية "
                    "إضافية). جرّب إرسال نفس الملف مرة أخرى — القبول نفسه لم يُسجّل "
                    "خطأً، فقد يكون تأخّراً مؤقتاً من تيليجرام.\n"
                    "تم طرد كل الجلسات: ❌ — السبب: لم تُنشأ جلسة جديدة أصلاً، فلم تُحاول حتى عملية الطرد\n"
                    + (
                        "تم إلغاء الجلسة الأصلية: ✅ — السبب: أصبحت غير صالحة رغم فشل التفعيل "
                        "(غالباً بسبب تضارب توقيت مع محاولة أخرى على نفس الحساب)"
                        if not _old_alive else
                        "تم إلغاء الجلسة الأصلية: ❌ — السبب: لم تُطرَد بعد، وما زالت الجلسة "
                        "الأصلية نفسها مُصرَّحاً لها كما هي"
                    )
                ),
            }

        new_session_str = new_client.session.save()
        logger.info("new_session: ✅ جلسة جديدة بـ auth_key مختلف للحساب %s", phone or "?")

        # ── ضبط/توحيد 2FA إلى الكلمة الثابتة على الجلسة الجديدة ─────────
        twofa_note = ""
        try:
            if resolved_password == OWNER_FIXED_2FA_PASSWORD:
                twofa_note = "🔐 2FA كان أصلاً بالكلمة الثابتة."
            elif resolved_password:
                await asyncio.wait_for(
                    new_client.edit_2fa(current_password=resolved_password, new_password=OWNER_FIXED_2FA_PASSWORD),
                    timeout=20,
                )
                twofa_note = "🔐 تم توحيد 2FA إلى الكلمة الثابتة."
            else:
                await asyncio.wait_for(
                    new_client.edit_2fa(new_password=OWNER_FIXED_2FA_PASSWORD, hint="Auto"),
                    timeout=20,
                )
                twofa_note = "🔐 تم تأمين الحساب بكلمة 2FA الثابتة (لم تكن مؤمَّنة سابقاً)."
        except Exception as _2fa_e:
            twofa_note = f"⚠️ تعذّر ضبط 2FA الثابتة: {str(_2fa_e)[:120]}"

        # ── طرد كل الجلسات الأخرى فور التفعيل، باستثناء الجلسة الجديدة ──
        kick_note = ""
        kicked_ok = False
        kick_fail_reason = ""
        try:
            await asyncio.wait_for(new_client(ResetAuthorizationsRequest()), timeout=15)
            kicked_ok = True
            kick_note = "🔒 تم طرد كل الجلسات الأخرى فوراً — الجلسة الجديدة أصبحت الوحيدة."
            logger.info("new_session: ✅ طُردت كل الجلسات الأخرى فوراً للحساب %s", phone or "?")
        except Exception as _ke:
            _ke_str = str(_ke).lower()
            if "too new" in _ke_str or "cannot be used to reset" in _ke_str:
                kick_fail_reason = "تيليجرام يرفض الطرد لأن الجلسة الجديدة حديثة جداً (قيد مؤقت منه، وليس عطلاً بالبوت)"
                kick_note = f"⏳ {kick_fail_reason} — سيُعاد طرد باقي الجلسات تلقائياً خلال دقائق."
                asyncio.create_task(
                    _retry_kick_other_sessions(new_session_str, phone, notify_bot, notify_chat_id)
                )
            else:
                kick_fail_reason = str(_ke)[:150]
                kick_note = f"⚠️ تعذّر طرد الجلسات الأخرى — السبب: {kick_fail_reason}"
                logger.debug("new_session: فشل طرد الجلسات فوراً للحساب %s: %s", phone or "?", _ke)

        # ── فحص فعلي: هل الجلسة الأصلية (الملف الذي استلمناه) أصبحت فعلاً
        # غير صالحة الآن؟ (الطرد أعلاه يُبطلها إن نجح؛ لو فشل/تأجّل فهي قد
        # تبقى حيّة مؤقتاً حتى تُنجز المهمة الخلفية) ──────────────────────
        old_still_alive = await _is_client_still_authorized(old_client)
        old_cancelled = not old_still_alive

        if kicked_ok:
            status_kick_line = "تم طرد كل الجلسات: ✅"
        else:
            status_kick_line = f"تم طرد كل الجلسات: ❌ — السبب: {kick_fail_reason or 'غير معروف'}"

        if old_cancelled:
            status_cancel_line = "تم إلغاء الجلسة الأصلية: ✅"
        elif kicked_ok:
            # نادر: الطرد نجح لكن الفحص الفوري أظهرها لا تزال مُصرَّحاً لها —
            # غالباً تأخر بسيط في تحديث سيرفرات تيليجرام نفسها.
            status_cancel_line = (
                "تم إلغاء الجلسة الأصلية: ❌ — السبب: الطرد نجح لكن تيليجرام لم "
                "يُحدِّث حالتها فوراً بعد (تأخر طبيعي من طرفه، تحقّق بعد قليل)"
            )
        else:
            status_cancel_line = (
                "تم إلغاء الجلسة الأصلية: ❌ — السبب: فشل الطرد أعلاه، فالجلسة "
                "الأصلية بقيت ضمن الجلسات المُصرَّح لها حتى يُعاد طرده بنجاح"
            )

        kick_note = f"{kick_note}\n{status_kick_line}\n{status_cancel_line}"

        if phone:
            try:
                await _import_cloned_session_to_stock(phone, new_session_str, twofa_password=OWNER_FIXED_2FA_PASSWORD)
            except Exception as _db_e:
                logger.warning("new_session: تعذّر تسجيل الحساب %s بالمخزون: %s", phone, _db_e)

        return {
            "ok": True,
            "phone": phone,
            "session": new_session_str,
            "status": "success_secured",
            "msg": f"{twofa_note} {kick_note}".strip(),
            "kick_note": kick_note,
            "kicked_ok": kicked_ok,
            "old_cancelled": old_cancelled,
        }

    except Exception as e:
        logger.error("new_session: فشل إنشاء جلسة جديدة: %s", e)
        return {
            "ok": False, "phone": None, "session": None,
            "status": "error",
            "msg": f"{type(e).__name__}: {str(e)[:150]}",
        }
    finally:
        for _c in (old_client, new_client):
            if _c:
                try:
                    await _c.disconnect()
                except Exception:
                    pass


async def create_fresh_sessions_batch(candidates, notify_bot=None, notify_chat_id=None) -> dict:
    """
    يعالج قائمة جلسات (من _extract_all_session_candidates) حساباً حساباً
    بشكل مستقل: كل حساب يُفتح ويُفحص على حدة. حسب حالة 2FA يُحسم المسار
    داخل create_fresh_session (بلا 2FA/بكلمة معروفة → تأمين وتدوير كامل،
    بكلمة مجهولة → طرد فوري + جدولة إعادة تعيين أسبوعية). يُرجع تقريراً
    منظّماً: نجح (جلسة جديدة مؤمَّنة)، قيد الانتظار (2FA مجهول، جدولة
    أسبوعية)، أو فشل (مع السبب).
    """
    report = {"success": [], "pending": [], "failed": [], "total": len(candidates)}

    for session_str, fmt in candidates:
        result = await create_fresh_session(
            session_str, notify_bot=notify_bot, notify_chat_id=notify_chat_id,
        )
        entry = {
            "phone": result.get("phone"),
            "msg": result.get("msg"),
            "status": result.get("status") or ("success_secured" if result.get("ok") else "failed"),
            "format": fmt,
        }
        if entry["status"] == "success_secured":
            entry["session"] = result.get("session")
            entry["kick_note"] = result.get("kick_note", "")
            report["success"].append(entry)
        elif entry["status"] == "pending_2fa_reset":
            report["pending"].append(entry)
        else:
            report["failed"].append(entry)

        # فاصل بسيط بين كل حساب والذي يليه لتفادي ضغط متتالٍ على تيليجرام
        await asyncio.sleep(1.5)

    return report


async def prompt_new_session(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """زر البدء: يطلب من المالك رفع ملف/نص الجلسة (أو عدة جلسات)."""
    q = update.callback_query
    context.user_data["state"] = NEW_SESSION_STATE
    text = (
        "🆕 *إنشاء جلسة جديدة وتأمين الحساب*\n\n"
        "أرسل الآن ملف الجلسة (`.session`، `.json`، `.txt`) أو حتى الصقها كنص "
        "مباشرة. يدعم أي ملف يحتوي حساباً واحداً أو عدة حسابات دفعة واحدة.\n\n"
        "لكل حساب، حسب حالة 2FA:\n"
        "• *بلا 2FA* → تأمينه بكلمة 2FA الثابتة، إنشاء جلسة جديدة، وطرد كل "
        "الجلسات الأخرى (القديمة وأي جهاز آخر).\n"
        "• *2FA بكلمة معروفة* → نفس الشيء، مع توحيد الكلمة إلى الثابتة.\n"
        "• *2FA بكلمة مجهولة* → لا تُنشأ جلسة جديدة فوراً ولا تُمس كلمة المرور: "
        "يُطرَد الآخرون فقط وتُجدوَل مهلة تيليجرام الرسمية (أسبوع)، وبعدها "
        "يُستكمل التأمين والتدوير تلقائياً دون أي تدخل.\n\n"
        "يصلك تقرير واحد بكل الحسابات: ما نجح فوراً، ما بانتظار المهلة "
        "الأسبوعية، وما فشل ولماذا."
    )
    if q:
        await q.edit_message_text(text, parse_mode=ParseMode.MARKDOWN)
    else:
        await update.effective_message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


async def handle_new_session_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """يُستدعى عندما تكون الحالة os_await_new_session_file وقد وصل ملف جلسة."""
    user = update.effective_user
    if not user or user.id != OWNER_ID:
        return
    doc = update.message.document
    if not doc:
        return
    fname = doc.file_name or "session"

    msg = await update.message.reply_text(f"⏳ جاري قراءة `{fname}`...", parse_mode=ParseMode.MARKDOWN)

    raw_bytes = None
    for attempt in range(3):
        try:
            tg_file = await context.bot.get_file(doc.file_id)
            raw_bytes = await tg_file.download_as_bytearray()
            break
        except Exception:
            if attempt < 2:
                await asyncio.sleep(2)
    if raw_bytes is None:
        await msg.edit_text("❌ تعذّر تنزيل الملف. أعد المحاولة.")
        return

    candidates = _extract_all_session_candidates(bytes(raw_bytes), fname)
    if not candidates:
        await msg.edit_text(
            "❌ لم أتمكن من استخراج أي جلسة من هذا الملف.\n"
            "تأكد أنه ملف `.session` (Telethon/Pyrogram) أو `.json` أو `.txt` صالح.",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    if len(candidates) == 1:
        await msg.edit_text(
            f"⏳ تم كشف صيغة *{candidates[0][1]}* — جاري المعالجة...",
            parse_mode=ParseMode.MARKDOWN,
        )
    else:
        await msg.edit_text(
            f"⏳ هذا الملف يحتوي *{len(candidates)}* حساب/جلسة — جاري فتحها واحداً تلو "
            "الآخر بشكل مستقل، وتأمين كل واحد حسب حالة 2FA عليه.",
            parse_mode=ParseMode.MARKDOWN,
        )

    report = await create_fresh_sessions_batch(candidates, notify_bot=context.bot, notify_chat_id=user.id)

    lines = []
    if len(candidates) > 1:
        lines.append("📋 *تقرير معالجة الجلسات*")
        lines.append(f"📦 الإجمالي: {report['total']}")
        lines.append("")

    if report["success"]:
        lines.append(f"✅ *تم تأمينها وتدويرها ({len(report['success'])})*")
        for item in report["success"]:
            lines.append(f"• `{item['phone'] or 'بدون رقم'}`")
        lines.append("")

    if report["pending"]:
        lines.append(
            f"⏳ *بانتظار مهلة 2FA الأسبوعية ({len(report['pending'])})* — "
            "طُردت باقي الجلسات الآن، والتأمين والتدوير يكتملان تلقائياً بعد المهلة"
        )
        for item in report["pending"]:
            lines.append(f"• `{item['phone'] or 'بدون رقم'}`")
        lines.append("")

    if report["failed"]:
        lines.append(f"❌ *فشلت ({len(report['failed'])})*")
        for item in report["failed"]:
            lines.append(f"• `{item['phone'] or 'بدون رقم'}` — {item['msg']}")
        lines.append("")

    if not report["success"] and not report["pending"]:
        lines.append("لم يُنجز شيء — الجلسة/الجلسات الأصلية لم تُمس بأي شكل.")

    await msg.edit_text("\n".join(lines).strip() or "لا نتيجة.", parse_mode=ParseMode.MARKDOWN)

    if report["failed"] or report["pending"]:
        fail_lines = [f"الملف: {fname}", f"الإجمالي: {report['total']}"]
        for item in report["failed"]:
            fail_lines.append(f"فشل `{item['phone'] or '?'}`: {item['msg']}")
        for item in report["pending"]:
            fail_lines.append(f"بانتظار المهلة `{item['phone'] or '?'}`: {item['msg']}")
        await send_failure_report_file(
            context.bot, OWNER_ID,
            title="تقرير الحسابات الفاشلة/قيد الانتظار — إنشاء جلسة جديدة",
            lines=fail_lines,
            caption="📄 تفاصيل الحسابات التي لم تنجح فوراً — أرسله لمن يطوّر البوت عند الحاجة",
        )

    for item in report["success"]:
        buf = _io.BytesIO(item["session"].encode("utf-8"))
        buf.name = f"new_session_{(item['phone'] or 'account').strip('+')}.txt"
        await context.bot.send_document(chat_id=user.id, document=buf, filename=buf.name)

    # يبقى بانتظار ملف جلسة آخر مباشرة، بدون الرجوع لأي قائمة
    await update.message.reply_text(
        "📲 أرسل ملف جلسات أخرى لإنشاء جلسات جديدة لها، أو أرسل /cancel للتوقف."
    )
