"""Part of the SMMMAIN Telegram bot.

شحن رصيد بوت الإيميلات بنجوم تيليجرام من داخل هذا البوت.

التدفق:
1) بوت الإيميلات يفتح رابط هذا البوت  ?start=ebtopup_<عدد النجوم>
2) يرسل هذا البوت فاتورة نجوم، وعند نجاح الدفع يسجّل الدفعة في جدول emailbot_topups.
3) بوت الإيميلات يسأل  /partner/topups?uid=  ويضيف الرصيد عنده، ثم يؤكد
   الاستلام عبر  /partner/topup-ack  فتُعلَّم الدفعة «مستلمة».
القراءة لا تغيّر شيئاً، والتأكيد وحده يُعلّم الدفعة، فلا تضيع دفعة إن فشلت إضافة الرصيد.
"""

from . import shared as _shared
globals().update({key: value for key, value in vars(_shared).items() if not key.startswith("__")})

from telegram import LabeledPrice, InlineKeyboardButton, InlineKeyboardMarkup
import html as _html

LINK_KEY_SETTING = "link_key"


def get_link_key() -> str:
    """مفتاح ربط بوت الإيميلات: يُضبط من لوحة المالك (زر استرجاع النجوم ← المفتاح)."""
    try:
        from .users import get_setting
        value = str(get_setting(LINK_KEY_SETTING) or "").strip()
    except Exception:
        value = ""
    return value


def set_link_key(value: str):
    from .users import set_setting
    set_setting(LINK_KEY_SETTING, value.strip())


EB_TOPUP_MIN_STARS = 1
EB_TOPUP_MAX_STARS = 10000  # حد تيليجرام لفاتورة واحدة
_EB_TABLE_READY = False


def ensure_eb_topup_table():
    global _EB_TABLE_READY
    if _EB_TABLE_READY:
        return
    with db_conn() as c:
        c.execute("""
        CREATE TABLE IF NOT EXISTS emailbot_topups (
            id         SERIAL PRIMARY KEY,
            user_id    BIGINT  NOT NULL,
            stars      INTEGER NOT NULL,
            charge_id  TEXT UNIQUE,
            claimed    BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'UTC'),
            claimed_at TIMESTAMP
        )""")
        c.execute("ALTER TABLE emailbot_topups ADD COLUMN IF NOT EXISTS refunded BOOLEAN NOT NULL DEFAULT FALSE")
        c.execute("ALTER TABLE emailbot_topups ADD COLUMN IF NOT EXISTS refund_acked BOOLEAN NOT NULL DEFAULT FALSE")
        c.execute("CREATE INDEX IF NOT EXISTS emailbot_topups_user_idx "
                  "ON emailbot_topups (user_id, claimed)")
    with db_conn() as c:
        c.execute("""
        CREATE TABLE IF NOT EXISTS emailbot_smm_orders (
            ref         TEXT PRIMARY KEY,
            user_id     BIGINT,
            service_id  INTEGER,
            quantity    INTEGER,
            stars       INTEGER,
            link        TEXT,
            status      TEXT NOT NULL DEFAULT 'processing',
            panel_order TEXT,
            error       TEXT,
            created_at  TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'UTC')
        )""")
    _EB_TABLE_READY = True


def eb_topup_list(user_id: int) -> list:
    """الدفعات غير المستلمة بعد لهذا المستخدم (قراءة فقط)."""
    ensure_eb_topup_table()
    with db_conn() as c:
        rows = c.execute(
            "SELECT id, stars FROM emailbot_topups "
            "WHERE user_id=%s AND claimed=FALSE AND refunded=FALSE ORDER BY id ASC LIMIT 50",
            (int(user_id),),
        ).fetchall()
        return [{"id": int(r["id"]), "stars": int(r["stars"])} for r in rows]


def eb_topup_ack(user_id: int, ids: list) -> int:
    """يعلّم الدفعات المذكورة مستلمة (فقط التي تخص هذا المستخدم)."""
    clean = [int(i) for i in ids if str(i).isdigit()][:100]
    if not clean:
        return 0
    ensure_eb_topup_table()
    with db_conn() as c:
        c.execute(
            "UPDATE emailbot_topups SET claimed=TRUE, claimed_at=NOW() "
            "WHERE user_id=%s AND claimed=FALSE AND id = ANY(%s)",
            (int(user_id), clean),
        )
    return len(clean)


def eb_topup_pending_refunds() -> list:
    """دفعات استُرجعت نجومها ولم يؤكد بوت الإيميلات سحب رصيدها بعد."""
    ensure_eb_topup_table()
    with db_conn() as c:
        rows = c.execute(
            "SELECT id, user_id, stars FROM emailbot_topups "
            "WHERE refunded=TRUE AND refund_acked=FALSE ORDER BY id ASC LIMIT 50"
        ).fetchall()
        return [{"id": int(r["id"]), "uid": int(r["user_id"]), "stars": int(r["stars"])} for r in rows]


def eb_topup_ack_refunds(ids: list) -> int:
    clean = [int(i) for i in ids if str(i).isdigit()][:100]
    if not clean:
        return 0
    ensure_eb_topup_table()
    with db_conn() as c:
        c.execute("UPDATE emailbot_topups SET refund_acked=TRUE "
                  "WHERE refunded=TRUE AND id = ANY(%s)", (clean,))
    return len(clean)


# ==================== طلبات «رشق لكل شيء» القادمة من بوت الإيميلات ====================
def _eb_service_row(service_id: int):
    with db_conn() as c:
        return c.execute(
            "SELECT id, name_ar, min_qty, max_qty, price_per_point, api_service_id, panel "
            "FROM services WHERE id=%s AND active=1 "
            "AND COALESCE(service_type,'smm') <> 'mandatory_sub' AND api_service_id IS NOT NULL",
            (int(service_id),)).fetchone()


def _eb_stars_cost(quantity: int, price_per_point) -> int:
    from .services import smm_service_cost_points, smm_stars_cost
    return int(smm_stars_cost(smm_service_cost_points(quantity, price_per_point)))


def eb_smm_quote(service_id: int, quantity: int) -> dict:
    """سعر الخدمة بالنجوم بنفس حساب البوت (التقريب لأعلى)."""
    row = _eb_service_row(service_id)
    if not row:
        return {"ok": False, "error": "not_found"}
    mn, mx = int(row["min_qty"] or 0), int(row["max_qty"] or 0)
    if not (mn <= int(quantity) <= mx):
        return {"ok": False, "error": "min_max", "min": mn, "max": mx}
    stars = _eb_stars_cost(int(quantity), row["price_per_point"])
    if stars <= 0:
        return {"ok": False, "error": "no_price"}
    return {"ok": True, "stars": stars, "min": mn, "max": mx, "name": str(row["name_ar"] or "")}


def eb_smm_order(ref: str, service_id: int, quantity: int, link: str, stars: int, uid: int) -> dict:
    """ينفّذ طلباً على موقع الرشق. المرجع ref يجعل التكرار آمناً (لا يُنفَّذ الطلب مرتين)."""
    ensure_eb_topup_table()
    ref = str(ref or "").strip()[:80]
    link = str(link or "").strip()[:500]
    if not ref or not link:
        return {"ok": False, "status": "failed", "error": "bad_request"}
    with db_conn() as c:
        old = c.execute("SELECT status, panel_order, error FROM emailbot_smm_orders WHERE ref=%s",
                        (ref,)).fetchone()
    if old:
        return {"ok": old["status"] == "ok", "status": old["status"],
                "order": old["panel_order"], "error": old["error"]}
    quote = eb_smm_quote(service_id, quantity)
    if not quote.get("ok"):
        return {"ok": False, "status": "failed", "error": quote.get("error", "quote")}
    if int(quote["stars"]) != int(stars):
        return {"ok": False, "status": "failed", "error": "price_changed", "stars": quote["stars"]}
    row = _eb_service_row(service_id)
    with db_conn() as c:
        c.execute(
            "INSERT INTO emailbot_smm_orders (ref,user_id,service_id,quantity,stars,link) "
            "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (ref) DO NOTHING",
            (ref, int(uid), int(service_id), int(quantity), int(stars), link))
    try:
        from .security import smm_create_order
        resp = smm_create_order(int(row["api_service_id"]), link, int(quantity), int(row["panel"] or 1))
    except Exception as exc:
        resp = {"error": f"{type(exc).__name__}: {exc}"}
    order_id = resp.get("order") if isinstance(resp, dict) else None
    with db_conn() as c:
        if order_id:
            c.execute("UPDATE emailbot_smm_orders SET status='ok', panel_order=%s WHERE ref=%s",
                      (str(order_id), ref))
        else:
            err = str((resp or {}).get("error") or resp)[:200]
            c.execute("UPDATE emailbot_smm_orders SET status='failed', error=%s WHERE ref=%s", (err, ref))
    if order_id:
        return {"ok": True, "status": "ok", "order": str(order_id)}
    return {"ok": False, "status": "failed", "error": "panel_error"}


async def maybe_handle_ebtopup_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """يعالج /start ebtopup_<n>. يعيد True إن كان الرابط من هذا النوع (وعولج)."""
    args = context.args or []
    if not args or not str(args[0]).startswith("ebtopup_"):
        return False
    user = update.effective_user
    message = update.effective_message
    raw = str(args[0]).split("_", 1)[1]
    if not raw.isdigit() or not (EB_TOPUP_MIN_STARS <= int(raw) <= EB_TOPUP_MAX_STARS):
        await message.reply_text(
            f"⚠️ عدد النجوم غير صالح. اختر عدداً من {EB_TOPUP_MIN_STARS} إلى "
            f"{EB_TOPUP_MAX_STARS:,} من بوت الإيميلات.")
        return True
    stars = int(raw)
    await context.bot.send_invoice(
        chat_id=user.id,
        title="شحن رصيد بوت الإيميلات",
        description=f"{stars} نجمة = ${stars * 0.01:.2f} تُضاف لرصيدك في بوت الإيميلات. لا يوجد استرجاع للنجوم.",
        payload=f"ebtopup_stars:{stars}:{user.id}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice("نجوم", stars)],
    )
    return True


async def ebtopup_pre_checkout(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.pre_checkout_query
    parts = (query.invoice_payload or "").split(":")
    if (
        len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit()
        and query.from_user.id == int(parts[2])
        and query.total_amount == int(parts[1])
        and str(query.currency or "").upper() == "XTR"
        and EB_TOPUP_MIN_STARS <= int(parts[1]) <= EB_TOPUP_MAX_STARS
    ):
        await query.answer(ok=True)
        return
    await query.answer(ok=False, error_message="حدث خطأ في التحقق من الدفع.")


async def ebtopup_successful_payment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    payment = update.message.successful_payment
    user = update.effective_user
    stars = int(payment.total_amount)
    charge_id = payment.telegram_payment_charge_id or f"update:{update.update_id}"
    ensure_eb_topup_table()
    with db_conn() as c:
        c.execute(
            "INSERT INTO emailbot_topups (user_id, stars, charge_id) VALUES (%s,%s,%s) "
            "ON CONFLICT (charge_id) DO NOTHING",
            (user.id, stars, charge_id),
        )
    try:
        from .owner_details import record_star_income
        record_star_income(payment, user)
    except Exception:
        logger.exception("تعذر تسجيل دخل نجوم شحن بوت الإيميلات")
    await update.message.reply_text(
        f"✅ تم استلام {stars} نجمة.\n"
        f"عد الآن إلى بوت الإيميلات، وسيُضاف ${stars * 0.01:.2f} إلى رصيدك خلال لحظات."
    )


# ==================== زر المالك: استرجاع النجوم + مفتاح الربط ====================
EBX_RESULTS_LIMIT = 12


def _ebx_menu_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔍 بحث عن دفعة", callback_data="ebx:search")],
        [InlineKeyboardButton("🔑 مفتاح ربط بوت الإيميلات", callback_data="ebx:key")],
        [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")],
    ])


_EBX_COLS = "telegram_payment_id, user_id, stars, kind, refunded, created_at"
_EBX_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
EBX_TG_PAGES = 30  # حتى 3000 عملية من سجل تيليجرام (100 لكل صفحة)


def _ebx_clean_query(text: str) -> str:
    q = str(text or "").strip().strip("`'\"<>()[]{}،,;؛ ")
    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if q.lower().startswith(prefix):
            q = q[len(prefix):]
            break
    return q.strip().split()[0] if q.split() else ""


def _ebx_local_by_user(uid: int) -> list:
    with db_conn() as c:
        rows = c.execute(
            f"SELECT {_EBX_COLS} FROM star_income_log WHERE user_id=%s "
            "ORDER BY created_at DESC LIMIT %s", (int(uid), EBX_RESULTS_LIMIT)).fetchall()
    return [dict(r) for r in rows]


def _ebx_local_by_charge(charge_id: str) -> list:
    with db_conn() as c:
        rows = c.execute(
            f"SELECT {_EBX_COLS} FROM star_income_log WHERE telegram_payment_id=%s LIMIT 1",
            (charge_id,)).fetchall()
    return [dict(r) for r in rows]


def _ebx_user_id_by_name(name: str):
    with db_conn() as c:
        row = c.execute(
            "SELECT user_id FROM users WHERE LOWER(username)=LOWER(%s) LIMIT 1",
            (name.lstrip("@"),)).fetchone()
    return int(row["user_id"]) if row else None


def _ebx_tx_to_row(tx):
    """يحوّل عملية من سجل تيليجرام إلى صف دفعة واردة (أو None إن لم تكن دفعة عضو)."""
    tid = str(getattr(tx, "id", "") or "")
    source = getattr(tx, "source", None)
    user = getattr(source, "user", None) if source is not None else None
    if not tid or user is None:
        return None
    payload = str(getattr(source, "invoice_payload", "") or "")
    return {
        "telegram_payment_id": tid,
        "user_id": int(user.id),
        "username": (getattr(user, "username", None) or ""),
        "stars": int(getattr(tx, "amount", 0) or 0),
        "kind": (payload.split(":", 1)[0][:40] or "telegram"),
        "refunded": False,
        "created_at": getattr(tx, "date", None),
    }


async def _ebx_scan_telegram(context, uid=None, name=None, charge=None):
    """يبحث مباشرة في سجل نجوم البوت لدى تيليجرام (getStarTransactions).

    يعيد (صفوف, ملاحظة_خطأ). هذا يجد الدفعات التي لم تُسجَّل محلياً (القديمة).
    """
    found, refunded_ids, note = {}, set(), ""
    name_l = (name or "").lstrip("@").lower()
    offset = 0
    for _ in range(EBX_TG_PAGES):
        try:
            res = await context.bot.get_star_transactions(offset=offset, limit=100)
        except Exception as exc:
            note = f"تعذر قراءة سجل تيليجرام: {str(exc)[:150]}"
            logger.warning("get_star_transactions failed: %s", exc)
            break
        txs = list(getattr(res, "transactions", None) or [])
        if not txs:
            break
        for tx in txs:
            tid = str(getattr(tx, "id", "") or "")
            receiver = getattr(tx, "receiver", None)
            if getattr(tx, "source", None) is None and getattr(
                    receiver, "user", None) is not None:
                refunded_ids.add(tid)  # عملية استرجاع بنفس رقم المعاملة الأصلية
                continue
            row = _ebx_tx_to_row(tx)
            if not row:
                continue
            hit = (
                (uid is not None and row["user_id"] == uid)
                or (name_l and row["username"].lower() == name_l)
                or (charge and tid == charge)
            )
            if hit and tid not in found:
                found[tid] = row
        if charge and charge in found:
            break
        offset += len(txs)
        if len(txs) < 100:
            break
    for tid in refunded_ids:
        if tid in found:
            found[tid]["refunded"] = True
    return list(found.values()), note


async def _ebx_resolve(context, text: str):
    """يبحث بالآيدي أو اليوزر (مع @ أو بدونه) أو معرّف المعاملة. يعيد (صفوف, ملاحظة)."""
    try:
        from .owner_details import od_ensure_tables
        await asyncio.to_thread(od_ensure_tables)
    except Exception:
        logger.exception("تعذر تجهيز جدول سجل النجوم")
    q = _ebx_clean_query(text)
    if not q:
        return [], "أرسل آيدي العضو أو يوزره أو معرّف المعاملة."

    uid = name = charge = None
    local = []
    exact_local = False
    if q.isdigit() and len(q) <= 12:
        uid = int(q)
        local = await asyncio.to_thread(_ebx_local_by_user, uid)
    elif q.startswith("@"):
        name = q.lstrip("@")
        uid = await asyncio.to_thread(_ebx_user_id_by_name, name)
        if uid:
            local = await asyncio.to_thread(_ebx_local_by_user, uid)
    else:
        local = await asyncio.to_thread(_ebx_local_by_charge, q)
        exact_local = bool(local)
        if not local:
            charge = q
            if _EBX_USERNAME_RE.match(q):
                name = q
                uid = await asyncio.to_thread(_ebx_user_id_by_name, q)
                if uid:
                    local = await asyncio.to_thread(_ebx_local_by_user, uid)

    remote, note = [], ""
    if not exact_local:
        remote, note = await _ebx_scan_telegram(context, uid=uid, name=name, charge=charge)

    merged = {r["telegram_payment_id"]: r for r in remote}
    for r in local:
        tid = str(r["telegram_payment_id"])
        old = merged.get(tid) or {}
        r = dict(r)
        r["refunded"] = bool(r.get("refunded") or old.get("refunded"))
        merged[tid] = r
    rows = sorted(merged.values(), key=lambda r: str(r.get("created_at") or ""), reverse=True)
    return rows[:EBX_RESULTS_LIMIT], note


def _ebx_label(row: dict) -> str:
    when = str(row.get("created_at") or "")[:16]
    mark = "↩️" if row.get("refunded") else "⭐"
    return f"{mark} {row['stars']} · {row.get('user_id') or '-'} · {when}"


async def handle_ebx_callback(update, context, q, data, user, is_own) -> bool:
    if not data.startswith("ebx:") or not is_own:
        return False
    try:
        return await _ebx_callback_impl(update, context, q, data)
    except Exception as exc:
        # أي خطأ يظهر للمالك بدل أن يضيع بصمت.
        logger.exception("❌ خطأ في زر استرجاع النجوم")
        try:
            await q.edit_message_text(
                f"⚠️ حدث خطأ: {_html.escape(type(exc).__name__ + ': ' + str(exc)[:300])}",
                reply_markup=_ebx_menu_kb())
        except Exception:
            pass
        return True


async def _ebx_callback_impl(update, context, q, data) -> bool:
    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    if action in ("search", "p", "back", "do", "yes"):
        try:
            from .owner_details import od_ensure_tables
            od_ensure_tables()
        except Exception:
            logger.exception("تعذر تجهيز جدول سجل النجوم")
    context.user_data["state"] = "main_menu"

    if action == "menu":
        await q.edit_message_text(
            "⭐ <b>استرجاع النجوم</b>\n\nابحث عن دفعة بآيدي العضو أو يوزره أو معرّف المعاملة، "
            "ثم اختر الدفعة التي تريد استرجاعها.",
            parse_mode=ParseMode.HTML, reply_markup=_ebx_menu_kb())
        return True

    if action == "search":
        context.user_data["state"] = "os_ebx_search"
        await q.edit_message_text(
            "🔍 أرسل <b>آيدي العضو</b> أو <b>@يوزره</b> أو <b>معرّف المعاملة</b>:",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="ebx:menu")]]))
        return True

    if action == "key":
        has = bool(get_link_key())
        context.user_data["state"] = "os_ebx_key"
        await q.edit_message_text(
            "🔑 <b>مفتاح ربط بوت الإيميلات</b>\n\n"
            f"الحالة: {'✅ مضبوط' if has else '❌ غير مضبوط'}\n\n"
            "أرسل كلمة السر الجديدة (8 أحرف فأكثر، بلا مسافات). يجب أن تكون نفس القيمة في بوت الإيميلات.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="ebx:menu")]]))
        return True

    results = context.user_data.get("ebx_results") or []
    try:
        idx = int(parts[2])
        row = results[idx]
    except (IndexError, ValueError):
        row = None

    if action == "p":
        if not row:
            await q.answer("انتهت الجلسة، ابحث من جديد.", show_alert=True)
            return True
        text = (
            "⭐ <b>تفاصيل الدفعة</b>\n\n"
            f"👤 العضو: <code>{row['user_id']}</code>\n"
            f"⭐ النجوم: <b>{row['stars']}</b>\n"
            f"🏷 النوع: {_html.escape(str(row.get('kind') or '-'))}\n"
            f"🕒 التاريخ: {str(row.get('created_at') or '')[:19]}\n"
            f"🧾 المعاملة: <code>{_html.escape(str(row['telegram_payment_id']))}</code>\n"
            f"الحالة: {'↩️ مستردة' if row.get('refunded') else '✅ غير مستردة'}\n\n"
            "ℹ️ تيليجرام يسمح باسترجاع الدفعة <b>كاملة</b> فقط، ولا يدعم استرجاع جزء منها."
        )
        rows = []
        if not row.get("refunded"):
            rows.append([InlineKeyboardButton("↩️ استرجاع كامل", callback_data=f"ebx:do:{idx}")])
        rows.append([InlineKeyboardButton("🔙 نتائج البحث", callback_data="ebx:back")])
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))
        return True

    if action == "back":
        await _ebx_show_results(q.edit_message_text, context)
        return True

    if action == "do":
        if not row or row.get("refunded"):
            await q.answer("لا يمكن استرجاع هذه الدفعة.", show_alert=True)
            return True
        warn = ""
        if row.get("kind") != "ebtopup_stars":
            warn = ("\n\n⚠️ هذه دفعة ليست شحن بوت الإيميلات: سيُعاد للعضو نجومه فقط، "
                    "ولن يُسحب منه ما اشتراه بها (جواهر أو خدمات).")
        else:
            warn = "\n\nسيُسحب الرصيد المقابل من حساب العضو في بوت الإيميلات (بقدر ما يتوفر)."
        await q.edit_message_text(
            f"❓ تأكيد استرجاع <b>{row['stars']}</b> نجمة للعضو <code>{row['user_id']}</code>؟" + warn,
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ نعم، استرجع", callback_data=f"ebx:yes:{idx}")],
                [InlineKeyboardButton("❌ إلغاء", callback_data=f"ebx:p:{idx}")]]))
        return True

    if action == "yes":
        if not row:
            await q.answer("انتهت الجلسة، ابحث من جديد.", show_alert=True)
            return True
        ok, msg = await ebx_refund_payment(context, str(row["telegram_payment_id"]), hint=row)
        if ok:
            row["refunded"] = True
        await q.edit_message_text(
            msg, parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 نتائج البحث", callback_data="ebx:back")]]))
        return True
    return False


async def _ebx_show_results(sender, context):
    results = context.user_data.get("ebx_results") or []
    note = context.user_data.get("ebx_note") or ""
    if not results:
        msg = "📭 لم أجد دفعة مطابقة، لا في سجل البوت ولا في سجل نجوم تيليجرام."
        if note:
            msg += f"\n\nℹ️ {note}"
        msg += "\n\nتأكد من الآيدي/اليوزر/معرّف المعاملة وأعد المحاولة."
        await sender(msg, reply_markup=_ebx_menu_kb())
        return
    rows = [[InlineKeyboardButton(_ebx_label(r), callback_data=f"ebx:p:{i}")] for i, r in enumerate(results)]
    rows.append([InlineKeyboardButton("🔙 رجوع", callback_data="ebx:menu")])
    text = "اختر الدفعة:" + (f"\n\nℹ️ {note}" if note else "")
    await sender(text, reply_markup=InlineKeyboardMarkup(rows))


async def handle_ebx_text(update, context, text: str, state: str) -> bool:
    try:
        return await _ebx_text_impl(update, context, text, state)
    except Exception as exc:
        logger.exception("❌ خطأ في إدخال استرجاع النجوم")
        context.user_data["state"] = "main_menu"
        try:
            await update.message.reply_text(
                f"⚠️ حدث خطأ: {type(exc).__name__}: {str(exc)[:300]}", reply_markup=_ebx_menu_kb())
        except Exception:
            pass
        return True


async def _ebx_text_impl(update, context, text: str, state: str) -> bool:
    if state == "os_ebx_search":
        context.user_data["state"] = "main_menu"
        try:
            results, note = await _ebx_resolve(context, text)
        except Exception as exc:
            logger.exception("فشل البحث عن دفعة نجوم")
            await update.message.reply_text(
                f"⚠️ تعذر البحث الآن: {type(exc).__name__}: {str(exc)[:200]}",
                reply_markup=_ebx_menu_kb())
            return True
        context.user_data["ebx_results"] = results
        context.user_data["ebx_note"] = note
        await _ebx_show_results(update.message.reply_text, context)
        return True
    if state == "os_ebx_key":
        value = (text or "").strip()
        if len(value) < 8 or len(value) > 128 or any(ch.isspace() for ch in value):
            await update.message.reply_text("⚠️ المفتاح لا يقل عن 8 أحرف وبلا مسافات. أرسله من جديد:")
            return True
        context.user_data["state"] = "main_menu"
        set_link_key(value)
        try:
            await update.message.delete()  # لا نترك المفتاح ظاهراً في المحادثة
        except Exception:
            pass
        await context.bot.send_message(
            update.effective_chat.id, "✅ تم حفظ مفتاح الربط. ضع نفس القيمة في بوت الإيميلات.",
            reply_markup=_ebx_menu_kb())
        return True
    return False


async def ebx_refund_payment(context, charge_id: str, hint: dict | None = None):
    """يسترجع دفعة نجوم كاملة. يعيد (نجح، رسالة للمالك).

    يعمل حتى لو كانت الدفعة غير مسجَّلة محلياً (دفعة قديمة): نأخذ بياناتها من
    نتيجة البحث في سجل تيليجرام (hint) ثم نسجّلها كمستردة.
    """
    ensure_eb_topup_table()
    try:
        from .owner_details import od_ensure_tables
        od_ensure_tables()
    except Exception:
        logger.exception("تعذر تجهيز جدول سجل النجوم")
    with db_conn() as c:
        row = c.execute(
            "SELECT user_id, stars, kind, refunded FROM star_income_log WHERE telegram_payment_id=%s",
            (charge_id,)).fetchone()
    row = dict(row) if row else (dict(hint) if hint else None)
    if not row:
        return False, "⚠️ الدفعة غير موجودة في السجل."
    if row.get("refunded"):
        return False, "ℹ️ هذه الدفعة مستردة من قبل."
    if not row.get("user_id"):
        return False, "⚠️ لا يوجد آيدي عضو لهذه الدفعة، لا يمكن استرجاعها."
    uid, stars, kind = int(row["user_id"]), int(row.get("stars") or 0), row.get("kind")

    def _save_refunded():
        with db_conn() as c:
            c.execute(
                "INSERT INTO star_income_log (telegram_payment_id,user_id,stars,kind,refunded) "
                "VALUES (%s,%s,%s,%s,TRUE) ON CONFLICT (telegram_payment_id) "
                "DO UPDATE SET refunded=TRUE", (charge_id, uid, stars, kind))

    try:
        await context.bot.refund_star_payment(user_id=uid, telegram_payment_charge_id=charge_id)
    except Exception as exc:
        err = str(exc)
        logger.exception("فشل استرجاع نجوم %s", charge_id)
        if "ALREADY_REFUNDED" in err.upper().replace(" ", "_"):
            try:
                await asyncio.to_thread(_save_refunded)
            except Exception:
                logger.exception("تعذر وسم الدفعة مستردة")
            return False, "ℹ️ تيليجرام يؤكد أن هذه الدفعة استُرجعت سابقاً، وتم تحديث السجل."
        return False, f"❌ رفض تيليجرام الاسترجاع: {_html.escape(err[:200])}"
    try:
        await asyncio.to_thread(_save_refunded)
    except Exception:
        logger.exception("تعذر وسم الدفعة مستردة")
    if kind == "ebtopup_stars":
        try:
            with db_conn() as c:
                c.execute(
                    "UPDATE emailbot_topups SET refunded=TRUE, claimed=TRUE, refund_acked=FALSE "
                    "WHERE charge_id=%s", (charge_id,))
        except Exception:
            logger.exception("تعذر تحديث جدول شحن بوت الإيميلات")
    try:
        await context.bot.send_message(uid, f"↩️ تم استرجاع {stars} نجمة إلى حسابك في تيليجرام.")
    except Exception:
        pass
    return True, f"✅ تم استرجاع {stars} نجمة للعضو <code>{uid}</code>."
