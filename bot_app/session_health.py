"""فحص صلاحية جلسات حسابات المالك وحذف الميتة منها بعد مهلة أسبوع.

آلية العمل
==========
1. المالك يضغط «🔎 فحص صلاحية الجلسات» (معلومات الحسابات).
   يُفحص كل حساب أضافه المالك (contributed_by IS NULL) وله جلسة محفوظة.
2. الجلسة الصالحة: تُصفَّر أي مهلة سابقة عليها.
3. الجلسة المنتهية: يحاول البوت أولاً استرجاعها (إعادة اتصال + أي جلسة بديلة
   محفوظة لنفس الرقم). إن فشل يبدأ عدّاد المهلة:
   - تُعلَّم last_authorized=FALSE فتخرج فوراً من البيع والرشق.
   - كل 24 ساعة يعيد البوت المحاولة (مهمة دورية كل ساعة تلتقط المستحق فقط).
   - بعد 7 محاولات يومية فاشلة متتالية يُحذف الحساب نهائياً (حذف فعلي لا سلة).
4. أخطاء الشبكة/المهلة/FloodWait «غير حاسمة»: لا تُحتسب أبداً كفشل، حتى لا
   يُحذف حساب سليم بسبب انقطاع عابر.
"""

import asyncio
import re
from typing import Dict, List, Optional, Tuple

from telethon import TelegramClient
from telethon.sessions import StringSession

from .database import db_conn
from .shared import OWNER_ID, TELEGRAM_API_HASH, TELEGRAM_API_ID, logger

SESSION_RETRY_INTERVAL_HOURS = 24
SESSION_MAX_FAILED_RETRIES = 7
SESSION_TRANSIENT_RECHECK_HOURS = 1
_SCAN_CONCURRENCY = 5

VALID = "valid"
INVALID = "invalid"
UNKNOWN = "unknown"

# أسماء أخطاء Telegram التي تعني أن مفتاح الجلسة نفسه مات نهائياً.
_DEAD_ERROR_NAMES = frozenset({
    "AuthKeyUnregisteredError",
    "AuthKeyInvalidError",
    "AuthKeyDuplicatedError",
    "AuthKeyPermEmptyError",
    "SessionRevokedError",
    "SessionExpiredError",
    "UserDeactivatedError",
    "UserDeactivatedBanError",
    "PhoneNumberBannedError",
})
_DEAD_ERROR_MARKERS = (
    "AUTH_KEY_UNREGISTERED",
    "AUTH_KEY_INVALID",
    "AUTH_KEY_DUPLICATED",
    "AUTH_KEY_PERM_EMPTY",
    "SESSION_REVOKED",
    "SESSION_EXPIRED",
    "USER_DEACTIVATED",
    "PHONE_NUMBER_BANNED",
)

# قفل واحد يمنع تداخل الفحص اليدوي مع المهمة الدورية.
_SCAN_LOCK = asyncio.Lock()
_BACKGROUND_TASKS: set = set()


# ─────────────────────────── فحص جلسة واحدة ───────────────────────────

def classify_session_error(exc: BaseException) -> str:
    """يصنّف خطأ Telethon: INVALID فقط إذا كانت الجلسة ميتة بشكل مؤكد."""
    if type(exc).__name__ in _DEAD_ERROR_NAMES:
        return INVALID
    text = f"{type(exc).__name__} {exc}".upper()
    if any(marker in text for marker in _DEAD_ERROR_MARKERS):
        return INVALID
    return UNKNOWN


async def _probe_once(session_string: str) -> Tuple[str, str]:
    try:
        client = TelegramClient(
            StringSession(session_string),
            int(TELEGRAM_API_ID),
            TELEGRAM_API_HASH,
        )
    except Exception:
        # نص جلسة تالف لا يمكن فتحه بأي طريقة.
        return INVALID, "نص الجلسة تالف"
    try:
        await asyncio.wait_for(client.connect(), timeout=20)
        me = await asyncio.wait_for(client.get_me(), timeout=15)
        if me is None:
            return INVALID, "الجلسة غير مصرّح بها (أُلغيت أو انتهت)"
        if getattr(me, "deleted", False):
            return INVALID, "الحساب محذوف"
        return VALID, ""
    except Exception as exc:  # noqa: BLE001 - نصنّف كل الأخطاء بالاسم
        verdict = classify_session_error(exc)
        if verdict == INVALID:
            return INVALID, f"{type(exc).__name__}"
        return UNKNOWN, f"{type(exc).__name__}: {str(exc)[:80]}"
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def probe_session(session_string: Optional[str]) -> Tuple[str, str]:
    """يفحص جلسة ويُرجع (VALID|INVALID|UNKNOWN, تفصيل).

    النتيجة غير الحاسمة تُعاد مرة ثانية بعد ثانيتين قبل الاستسلام لها.
    """
    session_string = str(session_string or "").strip()
    if not session_string:
        return INVALID, "لا توجد جلسة محفوظة"
    if not (TELEGRAM_API_ID and TELEGRAM_API_HASH):
        return UNKNOWN, "API_ID / API_HASH غير مضبوطين"
    status, detail = await _probe_once(session_string)
    if status == UNKNOWN:
        await asyncio.sleep(2)
        status, detail = await _probe_once(session_string)
    return status, detail


# ───────────────────────── محاولة استرجاع الجلسة ─────────────────────────

def _phone_variants(phone: str) -> List[str]:
    digits = re.sub(r"\D", "", str(phone or ""))
    variants = {str(phone or "").strip()}
    if digits:
        variants.update({digits, f"+{digits}"})
    return [v for v in variants if v]


def _alternative_sessions(phone: str, current_session: str) -> List[str]:
    """أي جلسة أخرى محفوظة لنفس الرقم في جداول البوت (غير الجلسة الميتة)."""
    found: List[str] = []
    variants = _phone_variants(phone)
    for table in ("account_buyback_offers", "supervisor_accounts"):
        try:
            with db_conn() as c:
                rows = c.execute(
                    f"SELECT session_string FROM {table} "
                    "WHERE phone_number = ANY(%s) "
                    "AND session_string IS NOT NULL AND BTRIM(session_string) <> '' "
                    "ORDER BY id DESC",
                    (variants,),
                ).fetchall()
            for row in rows:
                value = str(row["session_string"] or "").strip()
                if value and value != current_session and value not in found:
                    found.append(value)
        except Exception as exc:
            logger.warning(f"⚠️ تعذّر قراءة جلسات بديلة من {table}: {exc}")
    return found


async def attempt_session_recovery(stock_id: int, phone: str, current_session: str) -> bool:
    """يجرّب كل جلسة بديلة؛ أول جلسة صالحة تحلّ محل الميتة. True عند النجاح."""
    for alt in _alternative_sessions(phone, current_session):
        status, _ = await probe_session(alt)
        if status != VALID:
            continue
        try:
            with db_conn() as c:
                c.execute(
                    "UPDATE number_stock SET session_string=%s, last_authorized=TRUE, "
                    "sessions_reset=FALSE WHERE id=%s",
                    (alt, stock_id),
                )
            logger.info(f"♻️ استُرجعت جلسة الحساب {phone} من جلسة بديلة")
            return True
        except Exception as exc:
            logger.error(f"❌ فشل حفظ الجلسة المسترجعة للحساب {phone}: {exc}")
    return False


# ───────────────────────────── قراءة الحسابات ─────────────────────────────

def _load_owner_accounts(only_due: bool = False) -> List[dict]:
    """حسابات المالك التي لها جلسة. only_due: المنتهية التي حان موعد محاولتها."""
    sql = (
        "SELECT id, phone_number, session_string, assigned_to, ever_sold, "
        "       session_expired_at, session_fail_count, session_next_check_at "
        "FROM number_stock "
        "WHERE deleted_at IS NULL AND contributed_by IS NULL "
        "AND session_string IS NOT NULL AND BTRIM(session_string) <> '' "
    )
    if only_due:
        sql += (
            "AND session_expired_at IS NOT NULL "
            "AND (session_next_check_at IS NULL OR session_next_check_at <= NOW()) "
        )
    sql += "ORDER BY id ASC"
    with db_conn() as c:
        return [dict(r) for r in c.execute(sql).fetchall()]


# ─────────────────────────── تطبيق نتيجة الفحص ───────────────────────────

def _clear_raksh_cache() -> None:
    try:
        from .raksh_system.common import clear_raksh_session_cache
        clear_raksh_session_cache()
    except Exception as exc:
        logger.warning(f"⚠️ تعذّر تنظيف ذاكرة الرشق المؤقتة: {exc}")


def _mark_valid(row: dict) -> None:
    with db_conn() as c:
        c.execute(
            "UPDATE number_stock SET last_authorized=TRUE, session_expired_at=NULL, "
            "session_fail_count=0, session_next_check_at=NULL, session_fail_reason=NULL, "
            "session_last_checked_at=NOW() WHERE id=%s",
            (row["id"],),
        )


def _mark_checked_only(row: dict, *, retry_soon: bool) -> None:
    with db_conn() as c:
        if retry_soon and row.get("session_expired_at") is not None:
            c.execute(
                "UPDATE number_stock SET session_last_checked_at=NOW(), "
                "session_next_check_at=NOW() + (%s || ' hours')::interval WHERE id=%s",
                (str(SESSION_TRANSIENT_RECHECK_HOURS), row["id"]),
            )
        else:
            c.execute(
                "UPDATE number_stock SET session_last_checked_at=NOW() WHERE id=%s",
                (row["id"],),
            )


def _start_countdown(row: dict, reason: str) -> None:
    with db_conn() as c:
        c.execute(
            "UPDATE number_stock SET last_authorized=FALSE, session_expired_at=NOW(), "
            "session_fail_count=0, session_fail_reason=%s, session_last_checked_at=NOW(), "
            "session_next_check_at=NOW() + (%s || ' hours')::interval WHERE id=%s",
            (reason[:200], str(SESSION_RETRY_INTERVAL_HOURS), row["id"]),
        )


def _advance_countdown(row: dict, reason: str) -> int:
    """يزيد عدّاد الفشل المتتالي ويحجز المحاولة التالية بعد 24 ساعة."""
    with db_conn() as c:
        updated = c.execute(
            "UPDATE number_stock SET last_authorized=FALSE, "
            "session_fail_count=COALESCE(session_fail_count,0)+1, "
            "session_fail_reason=%s, session_last_checked_at=NOW(), "
            "session_next_check_at=NOW() + (%s || ' hours')::interval "
            "WHERE id=%s RETURNING session_fail_count",
            (reason[:200], str(SESSION_RETRY_INTERVAL_HOURS), row["id"]),
        ).fetchone()
    return int(updated["session_fail_count"]) if updated else 0


# ───────────────────────────── الحذف النهائي ─────────────────────────────

async def _best_effort_log_out(session_string: str) -> None:
    """طرد البوت من الحساب إن كان ممكناً (للجلسة الميتة غالباً لا يلزم شيء)."""
    if not (session_string and TELEGRAM_API_ID and TELEGRAM_API_HASH):
        return
    client = None
    try:
        client = TelegramClient(
            StringSession(session_string), int(TELEGRAM_API_ID), TELEGRAM_API_HASH
        )
        await asyncio.wait_for(client.connect(), timeout=10)
        if await asyncio.wait_for(client.get_me(), timeout=10) is not None:
            await asyncio.wait_for(client.log_out(), timeout=15)
    except Exception:
        pass
    finally:
        try:
            if client is not None:
                await client.disconnect()
        except Exception:
            pass


def _run_cleanup(sql: str, params: tuple, label: str) -> None:
    """تنظيف جدول فرعي؛ غيابه أو فشله لا يوقف الحذف (كل جدول بمعاملة مستقلة)."""
    try:
        with db_conn() as c:
            c.execute(sql, params)
    except Exception as exc:
        logger.warning(f"⚠️ تنظيف {label} أثناء حذف حساب ميت: {exc}")


async def purge_account_completely(row: dict) -> bool:
    """يمحو كل أثر للحساب من قاعدة البيانات والذاكرة. True عند نجاح الحذف."""
    stock_id = int(row["id"])
    phone = str(row.get("phone_number") or "")
    variants = _phone_variants(phone)

    await _best_effort_log_out(str(row.get("session_string") or "").strip())

    # بيانات مرتبطة بالرقم (الجدول الرئيسي يُحذف آخراً).
    _run_cleanup("DELETE FROM number_admins WHERE stock_id=%s", (stock_id,), "number_admins")
    _run_cleanup(
        "DELETE FROM raksh_channel_memberships WHERE phone_number = ANY(%s)",
        (variants,), "raksh_channel_memberships",
    )
    _run_cleanup(
        "DELETE FROM raksh_execution_usage WHERE phone_number = ANY(%s)",
        (variants,), "raksh_execution_usage",
    )
    _run_cleanup(
        "DELETE FROM raksh_order_items WHERE stock_id=%s OR phone_number = ANY(%s)",
        (stock_id, variants), "raksh_order_items",
    )
    _run_cleanup(
        "DELETE FROM reaction_post_accounts WHERE stock_id=%s",
        (stock_id,), "reaction_post_accounts",
    )
    _run_cleanup(
        "DELETE FROM account_media_assignments WHERE stock_id=%s OR phone_number = ANY(%s)",
        (stock_id, variants), "account_media_assignments",
    )
    for table in (
        "account_name_assignments",
        "account_bio_assignments",
        "account_username_assignments",
        "supervisor_accounts",
    ):
        _run_cleanup(
            f"DELETE FROM {table} WHERE phone_number = ANY(%s)", (variants,), table
        )

    # سجلات الشراء/البيع: تُمحى الجلسة وكلمة 2FA ويُفصل الرقم عن سجل الدفع
    # (يبقى سجل النقاط/النجوم نفسه حتى لا تتأثر حسابات المستخدمين).
    _run_cleanup(
        "DELETE FROM account_buyback_offers WHERE phone_number = ANY(%s) AND status <> 'paid'",
        (variants,), "account_buyback_offers",
    )
    _run_cleanup(
        "UPDATE account_buyback_offers SET session_string=NULL, twofa_password='', "
        "phone_number='' WHERE phone_number = ANY(%s)",
        (variants,), "account_buyback_offers(paid)",
    )
    _run_cleanup(
        "UPDATE number_star_purchases SET phone_number=NULL WHERE phone_number = ANY(%s)",
        (variants,), "number_star_purchases",
    )

    # الحذف الفعلي من الجدول الرئيسي: يختفي من كل القوائم وسلة المحذوفات.
    try:
        with db_conn() as c:
            c.execute("DELETE FROM number_stock WHERE id=%s", (stock_id,))
    except Exception as exc:
        logger.error(f"❌ فشل الحذف النهائي للحساب {phone}: {exc}")
        return False

    _clear_raksh_cache()
    logger.warning(f"🗑 حُذف الحساب {phone} نهائياً — جلسة منتهية بعد {SESSION_MAX_FAILED_RETRIES} محاولات")
    return True


# ───────────────────────────── معالجة حساب واحد ─────────────────────────────

async def process_account(row: dict, *, manual: bool) -> Dict:
    """يفحص حساباً ويطبّق القاعدة. outcome:
    valid | recovered | expired_new | expired_waiting | expired_retry |
    purged | purge_failed | unknown
    """
    base = {
        "stock_id": row["id"],
        "phone": str(row.get("phone_number") or ""),
        "fail_count": int(row.get("session_fail_count") or 0),
        "detail": "",
    }
    tracked = row.get("session_expired_at") is not None
    session_string = str(row.get("session_string") or "").strip()

    try:
        status, detail = await probe_session(session_string)
        base["detail"] = detail

        if status == VALID:
            await asyncio.to_thread(_mark_valid, row)
            return {**base, "outcome": "recovered" if tracked else "valid"}

        if status == UNKNOWN:
            await asyncio.to_thread(_mark_checked_only, row, retry_soon=tracked)
            return {**base, "outcome": "unknown"}

        # INVALID: جرّب الاسترجاع قبل أي إجراء.
        if await attempt_session_recovery(row["id"], base["phone"], session_string):
            await asyncio.to_thread(_mark_valid, row)
            _clear_raksh_cache()
            return {**base, "outcome": "recovered"}

        if not tracked:
            await asyncio.to_thread(_start_countdown, row, detail or "جلسة منتهية")
            _clear_raksh_cache()
            return {**base, "outcome": "expired_new", "fail_count": 0}

        if manual:
            # الضغط اليدوي لا يسرّع الحذف: المحاولات الرسمية يومية فقط.
            return {**base, "outcome": "expired_waiting"}

        count = await asyncio.to_thread(_advance_countdown, row, detail or "جلسة منتهية")
        base["fail_count"] = count
        if count >= SESSION_MAX_FAILED_RETRIES:
            ok = await purge_account_completely(row)
            return {**base, "outcome": "purged" if ok else "purge_failed"}
        return {**base, "outcome": "expired_retry"}
    except Exception as exc:
        logger.error(f"❌ خطأ أثناء معالجة جلسة الحساب {base['phone']}: {exc}")
        return {**base, "outcome": "unknown", "detail": f"{type(exc).__name__}"}


async def _process_many(rows: List[dict], *, manual: bool) -> List[Dict]:
    semaphore = asyncio.Semaphore(_SCAN_CONCURRENCY)

    async def _guarded(r: dict) -> Dict:
        async with semaphore:
            return await process_account(r, manual=manual)

    return list(await asyncio.gather(*(_guarded(r) for r in rows)))


# ───────────────────────────── التقارير ─────────────────────────────

def _split_text(text: str, limit: int = 3800) -> List[str]:
    chunks: List[str] = []
    current = ""
    for line in text.splitlines():
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit and current:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def build_manual_report(results: List[Dict]) -> str:
    groups: Dict[str, List[Dict]] = {}
    for item in results:
        groups.setdefault(item["outcome"], []).append(item)

    def _n(key: str) -> int:
        return len(groups.get(key, []))

    expired_total = _n("expired_new") + _n("expired_waiting") + _n("expired_retry")
    lines = [
        "🔎 نتيجة فحص صلاحية الجلسات",
        "",
        f"📦 الحسابات المفحوصة: {len(results):,}",
        f"✅ جلسات صالحة: {_n('valid'):,}",
        f"♻️ جلسات أُعيد فتحها: {_n('recovered'):,}",
        f"⏳ جلسات منتهية (قيد المهلة): {expired_total:,}",
        f"⚠️ تعذّر الفحص (انقطاع/مهلة — لم يُحتسب): {_n('unknown'):,}",
    ]
    if _n("purged"):
        lines.append(f"🗑 حُذفت نهائياً: {_n('purged'):,}")

    if expired_total:
        lines += [
            "",
            "الحسابات المنتهية جلستها:",
            f"يحاول البوت فتحها كل {SESSION_RETRY_INTERVAL_HOURS} ساعة، وتُحذف نهائياً "
            f"بعد {SESSION_MAX_FAILED_RETRIES} محاولات فاشلة متتالية.",
        ]
        for key, label in (
            ("expired_new", "🆕 رُصدت الآن"),
            ("expired_waiting", "⏳ مرصودة سابقاً"),
            ("expired_retry", "🔁 قيد المحاولة"),
        ):
            for item in groups.get(key, []):
                lines.append(
                    f"• {item['phone']} — {label} "
                    f"({item['fail_count']}/{SESSION_MAX_FAILED_RETRIES})"
                )
    if _n("recovered"):
        lines += ["", "♻️ أُعيد فتحها:"]
        lines += [f"• {i['phone']}" for i in groups["recovered"]]
    if _n("purged"):
        lines += ["", "🗑 المحذوفة نهائياً:"]
        lines += [f"• {i['phone']}" for i in groups["purged"]]
    if _n("purge_failed"):
        lines += ["", "❌ فشل حذفها (ستُعاد المحاولة تلقائياً):"]
        lines += [f"• {i['phone']}" for i in groups["purge_failed"]]
    return "\n".join(lines)


def build_daily_report(results: List[Dict]) -> Optional[str]:
    """تقرير المهمة اليومية؛ None إذا لم يحدث شيء يستحق الإبلاغ."""
    notable = [r for r in results if r["outcome"] in
               ("recovered", "purged", "purge_failed", "expired_retry")]
    if not notable:
        return None
    lines = ["🔎 تقرير فحص الجلسات اليومي", ""]
    for item in notable:
        outcome = item["outcome"]
        if outcome == "recovered":
            lines.append(f"♻️ {item['phone']} — عادت الجلسة تعمل")
        elif outcome == "expired_retry":
            lines.append(
                f"🔁 {item['phone']} — فشلت المحاولة "
                f"{item['fail_count']}/{SESSION_MAX_FAILED_RETRIES}"
            )
        elif outcome == "purged":
            lines.append(f"🗑 {item['phone']} — حُذف نهائياً بعد {SESSION_MAX_FAILED_RETRIES} محاولات")
        else:
            lines.append(f"❌ {item['phone']} — فشل الحذف وستُعاد المحاولة")
    return "\n".join(lines)


# ─────────────────────── نقاط الدخول (زر المالك + المهمة اليومية) ───────────────────────

def is_scan_running() -> bool:
    return _SCAN_LOCK.locked()


async def run_manual_session_scan(bot, chat_id: int) -> None:
    """الفحص اليدوي الكامل؛ يُرسل التقرير في المحادثة عند الانتهاء."""
    async with _SCAN_LOCK:
        try:
            rows = await asyncio.to_thread(_load_owner_accounts, False)
            if not rows:
                await bot.send_message(chat_id, "🔎 لا توجد حسابات لها جلسة محفوظة للفحص.")
                return
            results = await _process_many(rows, manual=True)
            report = build_manual_report(results)
            for chunk in _split_text(report):
                await bot.send_message(chat_id, chunk)
        except Exception as exc:
            logger.error(f"❌ فشل فحص صلاحية الجلسات: {exc}")
            try:
                await bot.send_message(chat_id, f"❌ فشل الفحص: {type(exc).__name__}")
            except Exception:
                pass


def start_manual_session_scan(bot, chat_id: int) -> bool:
    """يشغّل الفحص في الخلفية. False إذا كان فحص آخر جارياً."""
    if _SCAN_LOCK.locked():
        return False
    task = asyncio.create_task(run_manual_session_scan(bot, chat_id))
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return True


async def session_health_daily_job(context=None) -> None:
    """تعمل كل ساعة: تعالج فقط الحسابات المنتهية التي حان موعد محاولتها."""
    if _SCAN_LOCK.locked():
        return
    async with _SCAN_LOCK:
        try:
            rows = await asyncio.to_thread(_load_owner_accounts, True)
            if not rows:
                return
            results = await _process_many(rows, manual=False)
            report = build_daily_report(results)
            bot = getattr(context, "bot", None)
            if report and bot is not None and OWNER_ID:
                for chunk in _split_text(report):
                    await bot.send_message(OWNER_ID, chunk)
        except Exception as exc:
            logger.error(f"❌ فشلت مهمة فحص الجلسات اليومية: {exc}")
