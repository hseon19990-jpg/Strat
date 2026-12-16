"""
ميزة مستقلة: "إنشاء جلسة جديدة بدون 2FA"
──────────────────────────────────────────
المالك يرسل ملف جلسة قديمة (.session أو .json)، والبوت فوراً:
  1. يتصل بالجلسة القديمة ويتحقق أنها صالحة.
  2. يفتح جلسة جديدة فارغة ويطلب منها توكن دخول (ExportLoginTokenRequest).
  3. الجلسة القديمة تقبل هذا التوكن (AcceptLoginTokenRequest) — وهذه نفس
     آلية "ربط جهاز جديد" الرسمية في تيليجرام، ولا تمر أبداً عبر خطوة
     كلمة مرور 2FA، لأن الثقة تُنقَل من جلسة مصادَق عليها مسبقاً.
  4. عند تفعيل الجلسة الجديدة، تُرجَع للمالك كملف نصي منفصل.

هذا الملف لا يلمس:
  - كلمة مرور 2FA (لا يُزال، لا يُفعّل، لا يُطلب أبداً — الحساب يبقى محمياً بها).

بعد تفعيل الجلسة الجديدة، يطرد البوت تلقائياً كل الجلسات الأخرى على نفس
الحساب (الجلسة القديمة المستخدَمة للاستنساخ وأي جهاز آخر) عبر
ResetAuthorizationsRequest، بحيث تبقى الجلسة الجديدة وحدها المصرَّح لها. لو
رفض تيليجرام الطرد لأن الجلسة "جديدة جداً"، تُعاد المحاولة تلقائياً في الخلفية
كل بضع دقائق حتى تنجح.

الكشف التلقائي (auto_clone_session_entry) يسجّل كل جلسة جديدة فوراً في مخزون
الأرقام (number_stock) دون أي زر أو قائمة.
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
from telethon.tl.functions.auth import AcceptLoginTokenRequest, ExportLoginTokenRequest, ResetAuthorizationsRequest

from .shared import (
    OWNER_ID, TELEGRAM_API_ID, TELEGRAM_API_HASH,
    pyrogram_json_to_telethon, _maybe_convert_session,
)
from .database import db_conn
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

# ── مرجع حيّ لكل مهمة خلفية طويلة (إعادة محاولة الطرد) ──
# بايثون يحذّر رسمياً: asyncio.create_task() بدون الاحتفاظ بمرجع يعرّض
# المهمة لإلغاء مفاجئ بالـ garbage collector في منتصف تنفيذها، خصوصاً
# لمهمة قد تدوم حتى 30 دقيقة كهذه. نضيفها هنا ونحذفها تلقائياً عند الانتهاء.
_background_tasks: set = set()


def _spawn_background_task(coro):
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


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
                    if normalized:
                        return normalized, "TXT/StringSession"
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


def _extract_all_session_strings(raw_bytes: bytes, fname: str):
    """
    مثل _extract_session_string لكن تُرجع **كل** الحسابات الموجودة بالملف، لا
    أول واحد فقط. إصلاح لثغرة كانت موجودة: ملف JSON يحتوي قائمة (list) من
    عدة جلسات كان يُقرأ منه العنصر الأول فقط وتُتجاهَل بقية الحسابات كلياً
    بدون أي محاولة أو حتى رسالة خطأ عنهم. يُرجع list[(session_string, الصيغة)].
    ملفات .session (SQLite) وملفات .txt بسطر واحد ما زالت تحتوي حساباً واحداً
    فقط بطبيعتها، فتُرجع عنصراً واحداً كما كان.
    """
    fname_l = (fname or "").lower()

    if fname_l.endswith(".json") or fname_l.endswith(".txt"):
        try:
            raw_text = raw_bytes.decode("utf-8-sig", errors="ignore").strip()
            if raw_text.startswith("["):
                data = _json.loads(raw_text)
                if isinstance(data, list):
                    results = []
                    for item in data:
                        s = None
                        if isinstance(item, str):
                            s = _normalize_session_candidate(item.strip()) or item.strip()
                        elif isinstance(item, dict):
                            raw_s = (item.get("session_string") or item.get("session") or "").strip()
                            if raw_s:
                                s = _normalize_session_candidate(raw_s) or raw_s
                            elif "dc_id" in item and "auth_key" in item:
                                s = pyrogram_json_to_telethon(item)
                        if s:
                            results.append((s, "JSON/List[]"))
                    if results:
                        return results
        except Exception as e:
            logger.debug("new_session: تعذّر تحليل قائمة JSON (%s): %s", fname, e)

    # أي صيغة أخرى (حساب واحد): نعيد استخدام المستخرِج القديم كما هو.
    single, fmt = _extract_session_string(raw_bytes, fname)
    return [(single, fmt)] if single else []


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
    # تنبيه مهم: _maybe_convert_session بملف shared.py لا تُرجع فشلاً أبداً —
    # لو تعذّر عليها التحويل، تُرجع النص الخام كما هو (return s) بدل None/"".
    # لذلك لا يكفي الاعتماد على ناتجها وحده؛ نتحقق هنا يدوياً من أن الناتج
    # فعلاً بشكل Telethon StringSession الصحيح (يبدأ بـ"1" وطوله 353 أو 369
    # حرفاً — IPv4/IPv6 — كما هو موثّق بتعليق الدالة نفسها بـshared.py)، وإلا
    # نعتبره فشلاً ونُرجع None. هذا يمنع تسرّب نص عشوائي (من ملف ثنائي مثلاً)
    # كـ"جلسة صالحة" بالخطأ.
    converted = _maybe_convert_session(s)
    if converted and converted.startswith("1") and len(converted) in (353, 369):
        return converted
    return None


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
    # إصلاح: لا نُرجع النص الخام لو فشل التوحيد — نفس سبب الإصلاح بـ _parse_plain_token.
    return _normalize_session_candidate(candidate)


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
    أو Pyrogram)، ويُعيده فقط بعد توحيده بنجاح لصيغة Telethon StringSession
    صالحة. إصلاح مهم: لا يُرجع أبداً النص الخام غير المحوَّل — ملف ثنائي
    (ZIP/PDF/صورة...) بعد فك ترميزه بـ errors='ignore' كثيراً ما ينتج سطوراً
    طويلة بلا مسافات تبدو 'مرشّحة' رغم أنها ليست جلسة إطلاقاً؛ إرجاع الخام
    سابقاً كان يمرّرها كـ'جلسة' وهمية فتُفشِل الميزة على ملفات غير متعلقة بها
    إطلاقاً (كملفات ZIP الاستيراد الجماعي العادية)."""
    for line in (raw_text or "").splitlines():
        candidate = line.strip()
        if candidate and " " not in candidate and len(candidate) > 100:
            normalized = _normalize_session_candidate(candidate)
            if normalized:
                return normalized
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


def _is_text_session_candidate(text: str) -> bool:
    """فحص رخيص (بدون أي اتصال شبكة) لمعرفة هل نص رسالة عادية يُحتمل أنه جلسة،
    لتفادي محاولة الاتصال بتيليجرام على كل رسالة نصية عادية يرسلها المالك."""
    text = (text or "").strip()
    if not text:
        return False
    if text.startswith("{") or text.startswith("["):
        return _parse_json_session(text) is not None
    return _parse_plain_token(text) is not None


# امتدادات ملفات لا يمكن أبداً أن تكون جلسة مفردة — تُستبعد فوراً وبدون أي
# تحميل من الكاشف التلقائي، حتى تبقى مساراتها الأصلية (استيراد ZIP الجماعي
# مثلاً) تعمل دون أي تدخل من هذا الملف.
_NEVER_SESSION_EXTENSIONS = {
    ".zip", ".rar", ".7z", ".tar", ".gz",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp",
    ".mp4", ".mp3", ".mov", ".avi", ".ogg", ".wav",
    ".apk", ".exe", ".msi",
}


def _import_cloned_session_to_stock_sync(c, phone: str, session_string: str) -> bool:
    """يحفظ الجلسة الجديدة بمخزون الأرقام، بنفس حماية _import_one_session_bytes
    الأصلية: لا يكتب أبداً فوق رقم مُدار مسبقاً (sessions_reset) أو مؤجَّر
    حالياً لزبون (assigned_to). يُرجع True لو حفظ فعلياً، False لو تم تجاوزه
    حمايةً من تعارض الجلسات (دخول من مكانين) أو فتح اتصال بحساب لا يزال
    يُستخدم من زبون يدفع."""
    exists = c.execute(
        "SELECT id, sessions_reset, assigned_to FROM number_stock WHERE phone_number=%s",
        (phone,),
    ).fetchone()
    if exists and (exists["sessions_reset"] or exists["assigned_to"] is not None):
        return False
    if exists:
        c.execute(
            "UPDATE number_stock SET session_string=%s, assigned_to=NULL, assigned_at=NULL,"
            " source_type='auto_clone', forced_ref_excluded=FALSE WHERE phone_number=%s",
            (session_string, phone),
        )
    else:
        c.execute(
            "INSERT INTO number_stock "
            "(phone_number, session_string, source_type, forced_ref_excluded, referral_only)"
            " VALUES (%s,%s,'auto_clone',FALSE,FALSE)",
            (phone, session_string),
        )
    return True


async def _import_cloned_session_to_stock(phone: str, session_string: str) -> bool:
    """يحفظ الجلسة الجديدة المستنسَخة في مخزون الأرقام (number_stock) — هذا هو
    \"تسجيل الدخول\" الفعلي: الحساب يصبح جزءاً من مخزون البوت فوراً، إلا إذا
    كان مداراً مسبقاً أو مؤجَّراً حالياً لزبون (راجع _import_cloned_session_to_stock_sync)."""
    with db_conn() as c:
        return _import_cloned_session_to_stock_sync(c, phone, session_string)


async def _quick_validate_session(session_string: str, timeout: float = 10) -> bool:
    """تحقّق شبكي خفيف وسريع: هل هذا النص فعلاً جلسة تيليجرام مُصرَّح بها؟
    هذا هو الحارس الأساسي ضد الكشف الخاطئ (false positive): حتى لو مرّ نص
    عشوائي (من ملف ثنائي مثلاً) كل فحوصات الصيغة، فهو لن يجتاز هذا الاتصال
    الفعلي بتيليجرام إلا لو كان auth_key صحيحاً وموثّقاً فعلاً."""
    if not (TELEGRAM_API_ID and TELEGRAM_API_HASH):
        return False
    client = None
    try:
        client = TelegramClient(StringSession(session_string), int(TELEGRAM_API_ID), TELEGRAM_API_HASH)
        await asyncio.wait_for(client.connect(), timeout=timeout)
        return bool(await asyncio.wait_for(client.is_user_authorized(), timeout=timeout))
    except Exception:
        return False
    finally:
        if client:
            try:
                await client.disconnect()
            except Exception:
                pass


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

    candidate = None
    fname = "session"

    if message.document:
        fname = message.document.file_name or "session"
        fname_l = fname.lower()
        # ── استبعاد فوري بدون أي تحميل: هذي الامتدادات لا يمكن أبداً أن تكون
        # جلسة مفردة (ZIP الاستيراد الجماعي، صور، PDF...) — تترك لمسارها
        # الأصلي فوراً، بدون إهدار وقت تحميل الملف. ──
        if any(fname_l.endswith(ext) for ext in _NEVER_SESSION_EXTENSIONS):
            return False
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

    # ── الحارس الحاسم: تحقّق فعلي بالاتصال بتيليجرام قبل الالتزام بمعالجة
    # هذي الرسالة وإيقاف بقية المعالجات. لو فشل (حتى لو اجتاز كل فحوصات
    # الصيغة النصية)، نُرجع False بصمت فتكمل الرسالة طريقها الطبيعي —
    # هذا يحمي كل ميزة أخرى بالبوت تستخدم نصوصاً أو ملفات، بدل الاعتماد
    # فقط على تخمين الصيغة. ──
    if not await _quick_validate_session(candidate):
        return False

    msg = await message.reply_text(
        "⏳ تم اكتشاف جلسة — جاري إنشاء جلسة جديدة بدون 2FA وتسجيل الدخول بها تلقائياً...",
        parse_mode=ParseMode.MARKDOWN,
    )

    result = await create_fresh_session(candidate, notify_bot=context.bot, notify_chat_id=user.id)
    if not result["ok"]:
        await msg.edit_text(
            f"❌ لم أتمكن من إنشاء جلسة جديدة من هذا الإدخال.\n`{result['msg']}`",
            parse_mode=ParseMode.MARKDOWN,
        )
        return True

    phone = result["phone"] or "بدون رقم"
    if result["phone"]:
        try:
            saved = await _import_cloned_session_to_stock(result["phone"], result["session"])
            stock_note = (
                "📦 أُضيف الحساب إلى مخزون الأرقام وسُجِّل الدخول به فوراً."
                if saved else
                "⚠️ هذا الرقم مُدار مسبقاً أو مؤجَّر حالياً لزبون — تم تجاوز "
                "حفظه بالمخزون حمايةً من تعارض الجلسات (الجلسة الجديدة لا "
                "تزال صالحة وبالملف أدناه لو احتجتها يدوياً)."
            )
        except Exception as e:
            logger.exception("new_session: فشل حفظ الجلسة المستنسَخة في المخزون")
            stock_note = f"⚠️ تم إنشاء الجلسة لكن تعذّر حفظها في المخزون: `{e}`"
    else:
        stock_note = "⚠️ لم أتمكن من قراءة رقم الهاتف، لذا لم تُحفظ في المخزون (الجلسة لا تزال صالحة في الملف أدناه)."

    kick_note = result.get("kick_note", "")
    await msg.edit_text(
        "✅ *تم إنشاء جلسة جديدة وتسجيل الدخول بها مباشرة!*\n\n"
        f"📱 الحساب: `{phone}`\n"
        "🔒 لم تُستخدم أي كلمة مرور 2FA، ولم يتغيّر شيء بالجلسة الأصلية سوى طرد باقي الجلسات.\n"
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


async def create_fresh_session(old_session_str: str, notify_bot=None, notify_chat_id=None) -> dict:
    """
    يستخدم الجلسة القديمة لقبول توكن دخول لجلسة جديدة فارغة — بدون أي 2FA —
    ثم يطرد كل الجلسات الأخرى (القديمة وأي جهاز آخر) فور التفعيل، بحيث تبقى
    الجلسة الجديدة وحدها فقط. notify_bot/notify_chat_id اختياريان: إن مُرِّرا
    وتأخر الطرد (الجلسة جديدة جداً على تيليجرام)، يُبلَّغ المالك تلقائياً عند
    نجاح الطرد المؤجَّل.
    يُرجع dict: {"ok": bool, "phone": str|None, "session": str|None, "msg": str, "kick_note": str}
    """
    if not (TELEGRAM_API_ID and TELEGRAM_API_HASH):
        return {"ok": False, "phone": None, "session": None, "msg": "TELEGRAM_API_ID / TELEGRAM_API_HASH غير مضبوطَين."}

    old_client = None
    new_client = None
    try:
        old_client = TelegramClient(StringSession(old_session_str), int(TELEGRAM_API_ID), TELEGRAM_API_HASH)
        await asyncio.wait_for(old_client.connect(), timeout=20)
        if not await asyncio.wait_for(old_client.is_user_authorized(), timeout=10):
            return {"ok": False, "phone": None, "session": None, "msg": "الجلسة المُرسلة منتهية الصلاحية أو غير صالحة."}

        try:
            me = await asyncio.wait_for(old_client.get_me(), timeout=15)
            phone = "+" + str(getattr(me, "phone", "") or "").lstrip("+")
        except Exception:
            phone = None

        new_client = TelegramClient(StringSession(), int(TELEGRAM_API_ID), TELEGRAM_API_HASH)
        await asyncio.wait_for(new_client.connect(), timeout=20)

        # نقطة فشل معروفة: لو طلب تيليجرام ترحيل الجلسة الجديدة لمركز بيانات
        # آخر (LoginTokenMigrateTo)، لازم ننتقل لذاك المركز ونعيد الطلب قبل
        # القبول — وإلا الجلسة القديمة (على مركز مختلف) ترفض التوكن بصمت.
        # بعض الحسابات تحتاج أكثر من نقلة واحدة، لذلك نكرر حتى 3 مرات بدل
        # مرة واحدة فقط.
        qr = None
        migrated_to = []
        for _mig_attempt in range(3):
            qr = await asyncio.wait_for(
                new_client(ExportLoginTokenRequest(
                    api_id=int(TELEGRAM_API_ID),
                    api_hash=TELEGRAM_API_HASH,
                    except_ids=[],
                )),
                timeout=15,
            )
            if type(qr).__name__ != "LoginTokenMigrateTo":
                break
            migrated_to.append(qr.dc_id)
            await new_client._switch_dc(qr.dc_id)
        logger.info(
            "new_session: تصدير التوكن للحساب %s — DC نهائي=%s، نقلات=%s",
            phone or "?", getattr(new_client.session, "dc_id", "?"), migrated_to or "بلا",
        )

        await asyncio.wait_for(old_client(AcceptLoginTokenRequest(token=qr.token)), timeout=15)

        # تمديد مهلة التأكيد: 20 محاولة × 3 ثوانٍ = دقيقة كاملة بدل 20 ثانية
        # فقط — بعض الحسابات يتأخر تفعيلها عند تيليجرام أكثر من 20 ثانية.
        authorized = False
        for _ in range(20):
            await asyncio.sleep(3)
            try:
                if await asyncio.wait_for(new_client.is_user_authorized(), timeout=5):
                    authorized = True
                    break
            except Exception:
                pass

        if not authorized:
            logger.warning(
                "new_session: ⚠️ الحساب %s — قُبل التوكن لكن لم يتفعّل خلال 60 ثانية "
                "(DC نهائي=%s، نقلات=%s). قد يوجد جهاز جديد مُصرَّح له على الحساب "
                "دون أن نملك نص جلسته.",
                phone or "?", getattr(new_client.session, "dc_id", "?"), migrated_to or "بلا",
            )
            return {
                "ok": False,
                "phone": phone,
                "session": None,
                "msg": (
                    "تم قبول التوكن لكن لم تُفعَّل الجلسة الجديدة خلال 60 ثانية. "
                    "⚠️ تنبيه مهم: بما أن القبول نجح، قد يكون تيليجرام سجّل فعلاً "
                    "جهازاً جديداً على هذا الحساب رغم فشلنا بالحصول على نص جلسته — "
                    "راجع قائمة الأجهزة المرتبطة بالحساب (إن أمكن الوصول له يدوياً) "
                    "إذا احتجت التأكد أو إزالته."
                ),
            }

        new_session_str = new_client.session.save()
        logger.info("new_session: ✅ جلسة جديدة بـ auth_key مختلف للحساب %s", phone or "?")

        # ── طرد كل الجلسات الأخرى فور التفعيل، باستثناء الجلسة الجديدة ──
        kick_note = ""
        try:
            await asyncio.wait_for(new_client(ResetAuthorizationsRequest()), timeout=15)
            kick_note = "🔒 تم طرد كل الجلسات الأخرى فوراً — الجلسة الجديدة أصبحت الوحيدة."
            logger.info("new_session: ✅ طُردت كل الجلسات الأخرى فوراً للحساب %s", phone or "?")
        except Exception as _ke:
            _ke_str = str(_ke).lower()
            if "too new" in _ke_str or "cannot be used to reset" in _ke_str:
                kick_note = "⏳ الجلسة جديدة جداً على تيليجرام — سيُعاد طرد باقي الجلسات تلقائياً خلال دقائق."
                _spawn_background_task(
                    _retry_kick_other_sessions(new_session_str, phone, notify_bot, notify_chat_id)
                )
            else:
                kick_note = f"⚠️ تعذّر طرد الجلسات الأخرى: {str(_ke)[:120]}"
                logger.debug("new_session: فشل طرد الجلسات فوراً للحساب %s: %s", phone or "?", _ke)

        return {
            "ok": True,
            "phone": phone,
            "session": new_session_str,
            "msg": "تم إنشاء جلسة جديدة بنجاح بدون أي 2FA.",
            "kick_note": kick_note,
        }

    except Exception as e:
        logger.error("new_session: فشل إنشاء جلسة جديدة: %s", e)
        return {"ok": False, "phone": None, "session": None, "msg": f"{type(e).__name__}: {str(e)[:150]}"}
    finally:
        for _c in (old_client, new_client):
            if _c:
                try:
                    await _c.disconnect()
                except Exception:
                    pass


async def prompt_new_session(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """زر البدء: يطلب من المالك رفع ملف الجلسة القديمة."""
    q = update.callback_query
    context.user_data["state"] = NEW_SESSION_STATE
    text = (
        "🆕 *إنشاء جلسة جديدة بدون 2FA*\n\n"
        "أرسل الآن ملف الجلسة القديمة (`.session` أو `.json`).\n\n"
        "سيستخدم البوت هذه الجلسة فقط لقبول توكن دخول لجلسة جديدة فارغة — "
        "دون لمس كلمة مرور 2FA إطلاقاً. بعدها سيطرد تلقائياً كل الجلسات "
        "الأخرى على الحساب (القديمة وأي جهاز آخر) لتبقى الجلسة الجديدة وحدها.\n\n"
        "سترجع لك الجلسة الجديدة كملف نصّي منفصل."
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

    candidates = _extract_all_session_strings(bytes(raw_bytes), fname)
    if not candidates:
        await msg.edit_text(
            "❌ لم أتمكن من استخراج أي جلسة من هذا الملف.\n"
            "تأكد أنه ملف `.session` (Telethon/Pyrogram)، أو `.json` صالح "
            "(جلسة واحدة أو قائمة جلسات).",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    total = len(candidates)
    await msg.edit_text(
        f"⏳ تم اكتشاف *{total}* حساب{'ات' if total > 1 else ''} بالملف — "
        "جاري معالجتهم واحداً تلو الآخر (كل حساب يأخذ حتى دقيقة)...",
        parse_mode=ParseMode.MARKDOWN,
    )

    succeeded, failed = [], []
    for idx, (session_string, detected_format) in enumerate(candidates, start=1):
        try:
            await msg.edit_text(
                f"⏳ ({idx}/{total}) صيغة *{detected_format}* — جاري إنشاء جلسة جديدة...",
                parse_mode=ParseMode.MARKDOWN,
            )
        except Exception:
            pass

        result = await create_fresh_session(session_string, notify_bot=context.bot, notify_chat_id=user.id)
        if not result["ok"]:
            failed.append((result.get("phone") or f"حساب #{idx}", result["msg"]))
            continue

        succeeded.append(result)
        phone_note = f"📱 الحساب: `{result['phone']}`\n" if result["phone"] else ""
        kick_note = result.get("kick_note", "")
        buf = _io.BytesIO(result["session"].encode("utf-8"))
        buf.name = f"new_session_{(result['phone'] or f'{fname}_{idx}').strip('+')}.txt"
        await context.bot.send_document(
            chat_id=user.id,
            document=buf,
            filename=buf.name,
            caption=(
                f"✅ ({idx}/{total}) تم إنشاء جلسة جديدة!\n{phone_note}"
                "🔒 لم تُستخدم أي كلمة مرور 2FA.\n"
                f"{kick_note}"
            ),
        )

    # ── تقرير ختامي يجمع نتائج كل الحسابات ──
    lines = [f"🏁 *انتهت المعالجة: {len(succeeded)}/{total} نجح، {len(failed)}/{total} فشل.*"]
    if failed:
        lines.append("\n❌ *الفاشلة:*")
        for ph, m in failed:
            lines.append(f"• `{ph}` — {m[:150]}")
    await msg.edit_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

    # يبقى بانتظار ملف جلسة آخر مباشرة، بدون الرجوع لأي قائمة
    await update.message.reply_text(
        "📲 أرسل ملف جلسة أخرى لإنشاء جلسة جديدة لها، أو أرسل /cancel للتوقف."
    )
