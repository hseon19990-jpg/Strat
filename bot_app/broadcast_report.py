"""رسالة جماعية مع تقرير تفصيلي (زر «📢 رسالة جماعية» في إعدادات المالك).

التدفق: المالك يضغط الزر ← يرسل النص ← يُرسَل له نموذج أولاً (يتأكد البوت أن
تنسيق HTML سليم) ← يُرسَل لكل المستخدمين بسرعة آمنة ← يصله تقرير:
وصلت / حظروا البوت / حسابات غير متاحة / أخطاء أخرى + ملف بمعرّفات من لم تصلهم.
"""
import asyncio
import io
import time
from typing import Dict, List, Optional, Tuple

from telegram.constants import ParseMode

from .database import db_conn
from .shared import OWNER_ID, logger

SEND_DELAY_SECONDS = 0.05      # ≈ 20 رسالة/ثانية (حد تيليجرام ≈ 30)
MAX_RETRIES = 3
PROGRESS_EVERY_SECONDS = 8

DELIVERED = "delivered"
BLOCKED = "blocked"
UNAVAILABLE = "unavailable"
OTHER = "other"
PARSE_ERROR = "parse_error"

_LOCK = asyncio.Lock()
_TASKS: set = set()


def classify_send_error(exc: BaseException) -> Tuple[str, float]:
    """يُرجع (الفئة, ثواني الانتظار). الانتظار > 0 يعني: أعد المحاولة بعد المدة."""
    name = type(exc).__name__
    text = str(exc).lower()
    if name == "RetryAfter":
        retry = getattr(exc, "retry_after", 5)
        try:
            retry = retry.total_seconds()  # PTB 22 قد تُرجع timedelta
        except AttributeError:
            pass
        return OTHER, float(retry) + 1.0
    if name in ("TimedOut", "NetworkError"):
        return OTHER, 2.0
    if "blocked by the user" in text:
        return BLOCKED, 0.0
    if any(k in text for k in (
        "user is deactivated", "chat not found", "peer_id_invalid",
        "can't initiate conversation", "bot was kicked", "user not found",
    )):
        return UNAVAILABLE, 0.0
    if "can't parse entities" in text or "unsupported start tag" in text:
        return PARSE_ERROR, 0.0
    return OTHER, 0.0


async def _send_one(bot, user_id: int, text: str) -> str:
    for attempt in range(MAX_RETRIES + 1):
        try:
            await bot.send_message(user_id, text, parse_mode=ParseMode.HTML)
            return DELIVERED
        except Exception as exc:  # noqa: BLE001
            category, wait = classify_send_error(exc)
            if wait > 0 and attempt < MAX_RETRIES:
                await asyncio.sleep(wait)
                continue
            return category
    return OTHER


def _load_user_ids() -> List[int]:
    with db_conn() as c:
        rows = c.execute("SELECT DISTINCT user_id FROM users").fetchall()
    return [int(r["user_id"]) for r in rows if r["user_id"] is not None]


def build_report(total: int, counts: Dict[str, int], seconds: float) -> str:
    delivered = counts.get(DELIVERED, 0)
    pct = (delivered / total * 100) if total else 0.0
    return "\n".join([
        "📢 تقرير الرسالة الجماعية",
        "",
        f"👥 إجمالي المستخدمين: {total:,}",
        f"✅ وصلت: {delivered:,} ({pct:.1f}%)",
        f"🚫 حظروا البوت (لم تصلهم): {counts.get(BLOCKED, 0):,}",
        f"👻 حسابات محذوفة/غير متاحة (لم تصلهم): {counts.get(UNAVAILABLE, 0):,}",
        f"⚠️ فشل لأسباب أخرى: {counts.get(OTHER, 0):,}",
        "",
        f"⏱ المدة: {int(seconds)} ثانية",
    ])


def _failed_ids_file(failed: Dict[str, List[int]]) -> Optional[io.BytesIO]:
    if not any(failed.values()):
        return None
    labels = {BLOCKED: "حظروا البوت", UNAVAILABLE: "حسابات غير متاحة", OTHER: "أخطاء أخرى"}
    lines: List[str] = []
    for key in (BLOCKED, UNAVAILABLE, OTHER):
        ids = failed.get(key, [])
        if ids:
            lines.append(f"# {labels[key]} ({len(ids)})")
            lines.extend(str(i) for i in ids)
            lines.append("")
    buf = io.BytesIO("\n".join(lines).encode("utf-8"))
    buf.name = "not_reached_users.txt"
    return buf


async def run_broadcast(bot, chat_id: int, text: str, reply_markup=None) -> None:
    async with _LOCK:
        try:
            # 1) نموذج للمالك أولاً: يكشف خطأ تنسيق HTML قبل إزعاج الجميع.
            preview = await _send_one(bot, OWNER_ID, text)
            if preview == PARSE_ERROR:
                await bot.send_message(
                    chat_id,
                    "❌ تنسيق HTML في رسالتك غير صالح، لم يُرسَل شيء لأحد.\n"
                    "صحّح الوسوم (مثل <b>نص</b>) وأعد المحاولة.",
                    reply_markup=reply_markup,
                )
                return

            user_ids = [u for u in await asyncio.to_thread(_load_user_ids) if u != OWNER_ID]
            owner_in_users = OWNER_ID in await asyncio.to_thread(_load_user_ids)
            total = len(user_ids) + (1 if owner_in_users else 0)

            counts: Dict[str, int] = {DELIVERED: 1 if (owner_in_users and preview == DELIVERED) else 0}
            if owner_in_users and preview != DELIVERED:
                counts[preview] = counts.get(preview, 0) + 1
            failed: Dict[str, List[int]] = {BLOCKED: [], UNAVAILABLE: [], OTHER: []}
            if owner_in_users and preview in failed:
                failed[preview].append(OWNER_ID)

            status = await bot.send_message(
                chat_id, f"⏳ بدأ الإرسال إلى {total:,} مستخدم… (وصلك نموذج الرسالة أولاً)"
            )
            started = time.monotonic()
            last_progress = started

            # 2) الإرسال بسرعة آمنة.
            for index, uid in enumerate(user_ids, start=1):
                result = await _send_one(bot, uid, text)
                if result == PARSE_ERROR:
                    result = OTHER
                counts[result] = counts.get(result, 0) + 1
                if result in failed:
                    failed[result].append(uid)
                await asyncio.sleep(SEND_DELAY_SECONDS)
                if time.monotonic() - last_progress >= PROGRESS_EVERY_SECONDS:
                    last_progress = time.monotonic()
                    try:
                        await status.edit_text(
                            f"⏳ جارٍ الإرسال… {index:,}/{len(user_ids):,}\n"
                            f"✅ وصلت حتى الآن: {counts.get(DELIVERED, 0):,}"
                        )
                    except Exception:
                        pass

            # 3) التقرير.
            seconds = time.monotonic() - started
            await bot.send_message(
                chat_id, build_report(total, counts, seconds), reply_markup=reply_markup
            )
            report_file = _failed_ids_file(failed)
            if report_file is not None:
                await bot.send_document(
                    chat_id, report_file, caption="📄 معرّفات من لم تصلهم الرسالة"
                )
        except Exception as exc:  # noqa: BLE001
            logger.error(f"❌ فشلت الرسالة الجماعية: {exc}")
            try:
                await bot.send_message(chat_id, f"❌ توقف الإرسال بسبب خطأ: {type(exc).__name__}")
            except Exception:
                pass


async def start_broadcast(bot, chat_id: int, text: str, reply_markup=None) -> bool:
    """يشغّل الإرسال في الخلفية. False إذا كان هناك إرسال جارٍ."""
    if _LOCK.locked():
        await bot.send_message(chat_id, "⏳ هناك رسالة جماعية قيد الإرسال الآن، انتظر انتهاءها.")
        return False
    task = asyncio.create_task(run_broadcast(bot, chat_id, text, reply_markup))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return True
