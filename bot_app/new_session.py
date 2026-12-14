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
  - كلمة مرور 2FA (لا يُزال، لا يُفعّل، لا يُطلب أبداً).
  - الجلسة القديمة (لا تسجيل خروج، لا طرد أجهزة).
  - مخزون الأرقام (number_stock) — ما يسوي أي INSERT/UPDATE على قاعدة البيانات.

لو احتجت لاحقاً تربطه بالمخزون (تخزين الجلسة الجديدة تلقائياً)، أضف الاستدعاء
بنفسك بعد نجاح create_fresh_session، لأن هذا الملف تعمّد البقاء بسيطاً ومعزولاً.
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
from telegram.ext import ContextTypes
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.functions.auth import AcceptLoginTokenRequest, ExportLoginTokenRequest

from .shared import OWNER_ID, TELEGRAM_API_ID, TELEGRAM_API_HASH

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

    if fname_l.endswith(".json"):
        try:
            data = _json.loads(raw_bytes.decode("utf-8"))
            if isinstance(data, str):
                return data.strip(), "JSON/String"
            if isinstance(data, dict):
                raw_s = (data.get("session_string") or data.get("session") or "").strip()
                if raw_s:
                    return raw_s, "JSON"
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


async def create_fresh_session(old_session_str: str) -> dict:
    """
    يستخدم الجلسة القديمة لقبول توكن دخول لجلسة جديدة فارغة — بدون أي 2FA.
    يُرجع dict: {"ok": bool, "phone": str|None, "session": str|None, "msg": str}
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

        qr = await asyncio.wait_for(
            new_client(ExportLoginTokenRequest(
                api_id=int(TELEGRAM_API_ID),
                api_hash=TELEGRAM_API_HASH,
                except_ids=[],
            )),
            timeout=15,
        )

        # نقطة فشل معروفة: لو طلب تيليجرام ترحيل الجلسة الجديدة لمركز بيانات
        # آخر (LoginTokenMigrateTo)، لازم ننتقل لذاك المركز ونعيد الطلب قبل
        # القبول — وإلا الجلسة القديمة (على مركز مختلف) ترفض التوكن بصمت.
        if type(qr).__name__ == "LoginTokenMigrateTo":
            await new_client._switch_dc(qr.dc_id)
            qr = await asyncio.wait_for(
                new_client(ExportLoginTokenRequest(
                    api_id=int(TELEGRAM_API_ID),
                    api_hash=TELEGRAM_API_HASH,
                    except_ids=[],
                )),
                timeout=15,
            )

        await asyncio.wait_for(old_client(AcceptLoginTokenRequest(token=qr.token)), timeout=15)

        authorized = False
        for _ in range(10):
            await asyncio.sleep(2)
            try:
                if await asyncio.wait_for(new_client.is_user_authorized(), timeout=5):
                    authorized = True
                    break
            except Exception:
                pass

        if not authorized:
            return {"ok": False, "phone": phone, "session": None, "msg": "لم تُفعَّل الجلسة الجديدة خلال 20 ثانية بعد قبول التوكن."}

        new_session_str = new_client.session.save()
        logger.info("new_session: ✅ جلسة جديدة بـ auth_key مختلف للحساب %s", phone or "?")
        return {"ok": True, "phone": phone, "session": new_session_str, "msg": "تم إنشاء جلسة جديدة بنجاح بدون أي 2FA."}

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
        "دون لمس كلمة مرور 2FA إطلاقاً، ودون طرد أي جهاز، ودون أي تغيير على "
        "الجلسة القديمة نفسها.\n\n"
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

    session_string, detected_format = _extract_session_string(bytes(raw_bytes), fname)
    if not session_string:
        await msg.edit_text(
            "❌ لم أتمكن من استخراج الجلسة من هذا الملف.\n"
            "تأكد أنه ملف `.session` (Telethon/Pyrogram) أو `.json` صالح.",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    await msg.edit_text(
        f"⏳ تم كشف صيغة *{detected_format}* — جاري إنشاء جلسة جديدة...",
        parse_mode=ParseMode.MARKDOWN,
    )

    result = await create_fresh_session(session_string)
    if not result["ok"]:
        await msg.edit_text(
            f"❌ فشل إنشاء الجلسة الجديدة.\n`{result['msg']}`\n\n"
            "الجلسة القديمة لم تُمس بأي شكل.",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    phone_note = f"📱 الحساب: `{result['phone']}`\n" if result["phone"] else ""
    await msg.edit_text(
        "✅ *تم إنشاء جلسة جديدة بنجاح!*\n\n"
        f"{phone_note}"
        "🔒 لم تُستخدم أي كلمة مرور 2FA، ولم تُطرد أي جلسة، ولم يتغيّر شيء بالجلسة القديمة.\n\n"
        "الجلسة الجديدة بالملف المرفق 👇",
        parse_mode=ParseMode.MARKDOWN,
    )

    buf = _io.BytesIO(result["session"].encode("utf-8"))
    buf.name = f"new_session_{(result['phone'] or fname).strip('+')}.txt"
    await context.bot.send_document(chat_id=user.id, document=buf, filename=buf.name)

    # يبقى بانتظار ملف جلسة آخر مباشرة، بدون الرجوع لأي قائمة
    await update.message.reply_text(
        "📲 أرسل ملف جلسة أخرى لإنشاء جلسة جديدة لها، أو أرسل /cancel للتوقف."
    )
