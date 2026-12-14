"""بيع وشراء النجوم — العضو يبيع نجومه للبوت، ثم يسحب أرباحه بالدولار.

الدورة:
1. «بيع نجوم»: العضو يرسل عدد النجوم فيصله فاتورة نجوم (XTR). عند نجاح الدفع
   يُضاف إلى رصيده بالدولار (الافتراضي: 0.01$ لكل نجمة، أي 100 نجمة = 1$).
2. «سحب الأرباح»: يختار العضو طريقة السحب أولاً، ثم المبلغ بالدولار فقط،
   ثم بيانات الاستلام. يُحجز المبلغ فوراً من رصيده ويصل الطلب للمالك بزرّي
   «تم الدفع» / «رفض وإرجاع الرصيد».
3. «شراء نجوم»: شاشة برسالة يعدّلها المالك (تواصل مع المالك).

كل الرسائل والأسعار والحد الأدنى قابلة للتعديل من «إعدادات المالك»،
ويستطيع المالك إخفاء القسم عن الأعضاء بالكامل.
"""

from . import shared as _shared
globals().update({key: value for key, value in vars(_shared).items() if not key.startswith("__")})

from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP

# ───────────────────────── الثوابت والإعدادات ─────────────────────────
STARMKT_VISIBLE_KEY = "starmkt_visible"
STARMKT_MENU_MSG_KEY = "starmkt_menu_msg"
STARMKT_SELL_MSG_KEY = "starmkt_sell_msg"
STARMKT_BUY_MSG_KEY = "starmkt_buy_msg"
STARMKT_USD_PER_STAR_KEY = "starmkt_usd_per_star"
STARMKT_IQD_PER_USD_KEY = "starmkt_iqd_per_usd"
STARMKT_MIN_WITHDRAW_KEY = "starmkt_min_withdraw_usd"
STARMKT_MAX_SELL_KEY = "starmkt_max_sell_stars"
STARMKT_ORDERS_GROUP_KEY = "starmkt_orders_group"

DEFAULT_STARMKT_USD_PER_STAR = Decimal("0.01")   # كل نجمة = 1 سنت
DEFAULT_STARMKT_IQD_PER_USD = Decimal("1200")    # 1$ = 1200 دينار
DEFAULT_STARMKT_MIN_WITHDRAW = Decimal("1")      # أقل سحب 1$
DEFAULT_STARMKT_MAX_SELL = 10000                 # أقصى نجوم في فاتورة واحدة

STARMKT_PAYLOAD_PREFIX = "starmkt_sell:"
STARMKT_INVOICE_TTL_HOURS = 24

# مفتاح الطريقة: (الاسم، نوع بيانات الاستلام، هل هي دينار عراقي)
STARMKT_WD_METHODS = {
    "master": ("💳 ماستر كارد", "card", True),
    "asia": ("📱 آسيا سيل", "phone", True),
    "athir": ("📱 أثير", "phone", True),
    "superkey": ("🔑 سوبر كي", "superkey", True),
    "bnid": ("🟡 Binance ID (USDT)", "binance_id", False),
    "bep20": ("🟡 BEP20 (USDT)", "evm_address", False),
    "ton": ("💎 TON", "ton_address", False),
}

_STARMKT_DEST_PROMPTS = {
    "card": "💳 أرسل رقم بطاقة الماستر كارد:",
    "phone": "📱 أرسل رقم الهاتف الذي سيصله المبلغ:",
    "superkey": "🔑 أرسل رقم/معرّف حساب سوبر كي:",
    "binance_id": "🟡 أرسل Binance ID (أرقام فقط):",
    "evm_address": "🟡 أرسل عنوان محفظة BEP20 (يبدأ بـ 0x):",
    "ton_address": "💎 أرسل عنوان محفظة TON:",
}

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬،", "01234567890123456789.,,")


# ───────────────────────── دوال مساعدة نقية ─────────────────────────
def starmkt_parse_decimal(value, max_places: int = 6):
    """يحوّل نصاً (يقبل الأرقام العربية و$) إلى Decimal موجب، أو None."""
    raw = str(value or "").translate(_ARABIC_DIGITS).replace("$", "").replace(",", ".").strip()
    if not re.fullmatch(r"\d+(\.\d+)?", raw):
        return None
    try:
        number = Decimal(raw)
    except InvalidOperation:
        return None
    if not number.is_finite() or number <= 0:
        return None
    if -number.as_tuple().exponent > max_places:
        return None
    return number


def starmkt_parse_stars(value):
    """عدد نجوم صحيح موجب، أو None."""
    raw = str(value or "").translate(_ARABIC_DIGITS).replace(",", "").replace(".", "x").strip()
    if not re.fullmatch(r"\d{1,9}", raw):
        return None
    number = int(raw)
    return number if number > 0 else None


def starmkt_stars_to_usd(stars: int, usd_per_star: Decimal) -> Decimal:
    return (Decimal(int(stars)) * Decimal(usd_per_star)).quantize(Decimal("0.000001"), ROUND_DOWN)


def starmkt_money(value) -> str:
    amount = Decimal(value or 0).quantize(Decimal("0.01"), ROUND_DOWN)
    return f"{amount:,.2f}"


def starmkt_iqd(usd, iqd_per_usd) -> int:
    return int((Decimal(usd) * Decimal(iqd_per_usd)).to_integral_value(ROUND_HALF_UP))


def starmkt_validate_destination(kind: str, value: str):
    """يتحقق من بيانات الاستلام ويعيد القيمة المنظّفة أو None."""
    text = str(value or "").translate(_ARABIC_DIGITS).strip()
    if kind == "phone":
        digits = re.sub(r"[\s\-()]", "", text)
        return digits if re.fullmatch(r"\+?\d{8,15}", digits) else None
    if kind == "card":
        digits = re.sub(r"[\s\-]", "", text)
        return digits if re.fullmatch(r"\d{12,19}", digits) else None
    if kind == "binance_id":
        return text if re.fullmatch(r"\d{4,15}", text) else None
    if kind == "evm_address":
        return text if re.fullmatch(r"0x[0-9a-fA-F]{40}", text) else None
    if kind == "ton_address":
        if re.fullmatch(r"[A-Za-z0-9_\-]{48}", text) or re.fullmatch(r"-?\d:[0-9a-fA-F]{64}", text):
            return text
        return None
    if kind == "superkey":
        return text if 3 <= len(text) <= 60 and "\n" not in text else None
    return None


# ───────────────────────── الإعدادات ─────────────────────────
def is_starmkt_visible() -> bool:
    return str(get_setting(STARMKT_VISIBLE_KEY) or "1") == "1"


def _starmkt_decimal_setting(key: str, default: Decimal) -> Decimal:
    value = starmkt_parse_decimal(get_setting(key))
    return value if value is not None else default


def starmkt_usd_per_star() -> Decimal:
    return _starmkt_decimal_setting(STARMKT_USD_PER_STAR_KEY, DEFAULT_STARMKT_USD_PER_STAR)


def starmkt_iqd_per_usd() -> Decimal:
    return _starmkt_decimal_setting(STARMKT_IQD_PER_USD_KEY, DEFAULT_STARMKT_IQD_PER_USD)


def starmkt_min_withdraw() -> Decimal:
    return _starmkt_decimal_setting(STARMKT_MIN_WITHDRAW_KEY, DEFAULT_STARMKT_MIN_WITHDRAW)


def starmkt_max_sell() -> int:
    value = starmkt_parse_stars(get_setting(STARMKT_MAX_SELL_KEY))
    return value if value else DEFAULT_STARMKT_MAX_SELL


def get_starmkt_orders_chat():
    raw = str(get_setting(STARMKT_ORDERS_GROUP_KEY) or "").strip()
    if not raw:
        return None
    return int(raw) if re.fullmatch(r"-?\d+", raw) else raw


def _starmkt_rate_line() -> str:
    per_star = starmkt_usd_per_star()
    hundred = per_star * 100
    iqd = starmkt_iqd_per_usd()
    return (
        f"💱 كل 100 نجمة = ${hundred.normalize():f} (≈ {starmkt_iqd(hundred, iqd):,} دينار)\n"
        f"⭐ أي أن كل نجمة = ${per_star.normalize():f}"
    )


def starmkt_menu_text() -> str:
    custom = str(get_setting(STARMKT_MENU_MSG_KEY) or "").strip()
    return custom or "⭐ بيع وشراء النجوم\n\nاختر ما تريده من الخيارات أدناه 👇"


def starmkt_sell_text() -> str:
    custom = str(get_setting(STARMKT_SELL_MSG_KEY) or "").strip()
    if custom:
        return custom
    return (
        "👋 مرحباً، نقوم بشراء النجوم منك.\n\n"
        f"{_starmkt_rate_line()}\n\n"
        "اضغط «قم بعملية البيع» للمتابعة."
    )


def starmkt_buy_text() -> str:
    custom = str(get_setting(STARMKT_BUY_MSG_KEY) or "").strip()
    return custom or "🛒 لشراء النجوم تواصل مع المالك."


# ───────────────────────── قاعدة البيانات ─────────────────────────
def starmkt_get_balance(user_id: int) -> Decimal:
    with db_conn() as c:
        row = c.execute(
            "SELECT balance_usd FROM star_market_balances WHERE user_id=%s", (int(user_id),)
        ).fetchone()
    return Decimal(row["balance_usd"]) if row else Decimal("0")


def create_starmkt_sale(user, stars: int, usd_amount: Decimal) -> dict:
    """ينشئ طلب بيع بانتظار الدفع ويلغي أي فاتورة قديمة غير مدفوعة للعضو."""
    with db_conn() as c:
        c.execute(
            """
            UPDATE star_market_sales SET status='cancelled', updated_at=NOW()
            WHERE user_id=%s AND status='awaiting_payment' AND telegram_payment_id IS NULL
            """,
            (user.id,),
        )
        row = c.execute(
            """
            INSERT INTO star_market_sales (user_id, user_name, user_username, stars, usd_amount)
            VALUES (%s,%s,%s,%s,%s) RETURNING *
            """,
            (user.id, user.full_name or "", user.username or "", int(stars), usd_amount),
        ).fetchone()
    return dict(row)


def cancel_starmkt_sale(sale_id: int, user_id: int) -> None:
    with db_conn() as c:
        c.execute(
            """
            UPDATE star_market_sales SET status='cancelled', updated_at=NOW()
            WHERE id=%s AND user_id=%s AND status='awaiting_payment'
              AND telegram_payment_id IS NULL
            """,
            (int(sale_id), int(user_id)),
        )


def validate_starmkt_invoice(sale_id: int, user_id: int, stars: int) -> bool:
    with db_conn() as c:
        row = c.execute(
            f"""
            SELECT id FROM star_market_sales
            WHERE id=%s AND user_id=%s AND status='awaiting_payment' AND stars=%s
              AND created_at > NOW() - INTERVAL '{STARMKT_INVOICE_TTL_HOURS} hours'
            """,
            (int(sale_id), int(user_id), int(stars)),
        ).fetchone()
    return bool(row)


def claim_starmkt_sale(sale_id: int, user_id: int, stars: int, charge_id: str) -> tuple:
    """يؤكد الدفعة مرة واحدة فقط ويضيف الرصيد في المعاملة نفسها."""
    with db_conn() as c:
        sale = c.execute(
            """
            UPDATE star_market_sales
            SET status='paid', telegram_payment_id=%s, paid_at=NOW(), updated_at=NOW()
            WHERE id=%s AND user_id=%s AND status='awaiting_payment' AND stars=%s
            RETURNING *
            """,
            (charge_id, int(sale_id), int(user_id), int(stars)),
        ).fetchone()
        if sale:
            bal = c.execute(
                """
                INSERT INTO star_market_balances (user_id, balance_usd)
                VALUES (%s,%s)
                ON CONFLICT (user_id) DO UPDATE
                SET balance_usd = star_market_balances.balance_usd + EXCLUDED.balance_usd,
                    updated_at = NOW()
                RETURNING balance_usd
                """,
                (int(user_id), sale["usd_amount"]),
            ).fetchone()
            return "claimed", dict(sale), Decimal(bal["balance_usd"])
        existing = c.execute(
            "SELECT * FROM star_market_sales WHERE id=%s", (int(sale_id),)
        ).fetchone()
    if existing and existing.get("telegram_payment_id") == charge_id:
        return "duplicate_update", dict(existing), None
    return "invalid", dict(existing) if existing else None, None


def create_starmkt_withdrawal(user, method: str, destination: str, usd: Decimal, iqd: int) -> tuple:
    """يحجز المبلغ من الرصيد ويسجّل الطلب في معاملة واحدة."""
    with db_conn() as c:
        updated = c.execute(
            """
            UPDATE star_market_balances
            SET balance_usd = balance_usd - %s, updated_at = NOW()
            WHERE user_id=%s AND balance_usd >= %s
            RETURNING balance_usd
            """,
            (usd, user.id, usd),
        ).fetchone()
        if not updated:
            return "insufficient", None, None
        row = c.execute(
            """
            INSERT INTO star_market_withdrawals
                (user_id, user_name, user_username, method, destination, usd_amount, iqd_amount)
            VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *
            """,
            (user.id, user.full_name or "", user.username or "", method, destination, usd, int(iqd)),
        ).fetchone()
    return "ok", dict(row), Decimal(updated["balance_usd"])


def get_starmkt_withdrawal(wd_id: int):
    with db_conn() as c:
        row = c.execute(
            "SELECT * FROM star_market_withdrawals WHERE id=%s", (int(wd_id),)
        ).fetchone()
    return dict(row) if row else None


def resolve_starmkt_withdrawal(wd_id: int, actor_id: int, paid: bool) -> tuple:
    """يغلق طلب سحب معلق: دفع، أو رفض مع إرجاع المبلغ إلى رصيد العضو."""
    new_status = "paid" if paid else "rejected"
    with db_conn() as c:
        row = c.execute(
            """
            UPDATE star_market_withdrawals
            SET status=%s, resolved_by=%s, resolved_at=NOW()
            WHERE id=%s AND status='pending'
            RETURNING *
            """,
            (new_status, int(actor_id), int(wd_id)),
        ).fetchone()
        if not row:
            current = c.execute(
                "SELECT * FROM star_market_withdrawals WHERE id=%s", (int(wd_id),)
            ).fetchone()
            return "already", dict(current) if current else None
        if not paid:
            c.execute(
                """
                INSERT INTO star_market_balances (user_id, balance_usd)
                VALUES (%s,%s)
                ON CONFLICT (user_id) DO UPDATE
                SET balance_usd = star_market_balances.balance_usd + EXCLUDED.balance_usd,
                    updated_at = NOW()
                """,
                (row["user_id"], row["usd_amount"]),
            )
    return new_status, dict(row)


def list_pending_starmkt_withdrawals(limit: int = 20) -> list:
    with db_conn() as c:
        rows = c.execute(
            "SELECT * FROM star_market_withdrawals WHERE status='pending' ORDER BY id LIMIT %s",
            (int(limit),),
        ).fetchall()
    return [dict(r) for r in rows]


def count_pending_starmkt_withdrawals() -> int:
    try:
        with db_conn() as c:
            row = c.execute(
                "SELECT COUNT(*) AS cnt FROM star_market_withdrawals WHERE status='pending'"
            ).fetchone()
        return int((row or {}).get("cnt") or 0)
    except Exception:
        return 0


# ───────────────────────── واجهة العضو ─────────────────────────
async def _starmkt_edit(q, text: str, markup=None, html_mode: bool = False) -> None:
    kwargs = {"reply_markup": markup}
    if html_mode:
        kwargs["parse_mode"] = ParseMode.HTML
    try:
        await q.edit_message_text(text, **kwargs)
    except Exception as exc:
        if "not modified" in str(exc).lower():
            return
        try:
            await q.message.reply_text(text, **kwargs)
        except Exception:
            logger.exception("تعذر عرض شاشة بيع وشراء النجوم")


def _starmkt_back(target: str = "starmkt:menu", label: str = "🔙 رجوع") -> list:
    return [InlineKeyboardButton(label, callback_data=target)]


def _starmkt_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⭐ بيع نجوم", callback_data="starmkt:sell"),
         InlineKeyboardButton("🛒 شراء نجوم", callback_data="starmkt:buy")],
        [InlineKeyboardButton("💸 سحب الأرباح", callback_data="starmkt:wd")],
        _starmkt_back("main_menu", "🔙 القائمة الرئيسية"),
    ])


async def _starmkt_show_menu(q, context) -> None:
    context.user_data["state"] = "main_menu"
    for key in ("starmkt_wd_method", "starmkt_wd_usd", "starmkt_wd_dest"):
        context.user_data.pop(key, None)
    await _starmkt_edit(q, starmkt_menu_text(), _starmkt_menu_markup())


async def _starmkt_show_withdraw_methods(q, context, user) -> None:
    context.user_data["state"] = "main_menu"
    balance = await asyncio.to_thread(starmkt_get_balance, user.id)
    minimum = starmkt_min_withdraw()
    head = f"💸 سحب الأرباح\n\n💰 رصيدك: ${starmkt_money(balance)}\n📉 الحد الأدنى للسحب: ${minimum.normalize():f}\n\n"
    if balance < minimum:
        await _starmkt_edit(
            q,
            head + "⚠️ رصيدك أقل من الحد الأدنى للسحب. بع بعض النجوم أولاً.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("⭐ بيع نجوم", callback_data="starmkt:sell")],
                _starmkt_back(),
            ]),
        )
        return
    rows = [
        [InlineKeyboardButton(label, callback_data=f"starmkt:wd:m:{key}")]
        for key, (label, _kind, _iqd) in STARMKT_WD_METHODS.items()
    ]
    rows.append(_starmkt_back())
    await _starmkt_edit(q, head + "اختر طريقة السحب:", InlineKeyboardMarkup(rows))


async def _starmkt_send_sell_invoice(update, context, user, stars: int) -> None:
    message = update.message
    usd = starmkt_stars_to_usd(stars, starmkt_usd_per_star())
    sale = await asyncio.to_thread(create_starmkt_sale, user, stars, usd)
    context.user_data["state"] = "main_menu"
    try:
        await context.bot.send_invoice(
            chat_id=user.id,
            title="بيع نجوم",
            description=f"بيع {stars:,} نجمة مقابل ${starmkt_money(usd)} تُضاف إلى رصيد أرباحك",
            payload=f"{STARMKT_PAYLOAD_PREFIX}{sale['id']}",
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice("نجوم", int(stars))],
        )
    except Exception:
        logger.exception("تعذر إرسال فاتورة بيع النجوم للمستخدم %s", user.id)
        await asyncio.to_thread(cancel_starmkt_sale, sale["id"], user.id)
        await message.reply_text(
            "⚠️ تعذر إنشاء الفاتورة الآن. جرّب عدداً أقل أو أعد المحاولة بعد قليل.",
            reply_markup=InlineKeyboardMarkup([_starmkt_back("starmkt:sell")]),
        )
        return
    await message.reply_text(
        f"🧾 تم إنشاء الفاتورة: {stars:,} نجمة = ${starmkt_money(usd)}\n"
        "ادفعها من الفاتورة أعلاه ليُضاف المبلغ إلى رصيد أرباحك.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("💸 سحب الأرباح", callback_data="starmkt:wd")],
            _starmkt_back("starmkt:menu", "🔙 رجوع"),
        ]),
    )


def _starmkt_withdraw_summary(method_key: str, usd: Decimal, dest: str) -> str:
    label, _kind, is_iqd = STARMKT_WD_METHODS[method_key]
    text = (
        "📝 تأكيد طلب السحب\n\n"
        f"💳 الطريقة: {label}\n"
        f"💵 المبلغ: ${starmkt_money(usd)}\n"
    )
    if is_iqd:
        text += f"🇮🇶 يعادل: {starmkt_iqd(usd, starmkt_iqd_per_usd()):,} دينار\n"
    text += f"📍 بيانات الاستلام: {dest}\n\nهل البيانات صحيحة؟"
    return text


# ───────────────────────── طلبات السحب عند المالك ─────────────────────────
def _starmkt_wd_text(wd: dict, heading: str, footer: str = "") -> str:
    label, _kind, is_iqd = STARMKT_WD_METHODS.get(wd["method"], (wd["method"], "", False))
    username = f"@{html.escape(wd['user_username'])}" if wd.get("user_username") else "—"
    lines = [
        heading,
        "",
        f"🧾 رقم الطلب: <b>SW-{wd['id']}</b>",
        f"👤 العضو: {html.escape(wd.get('user_name') or '')} ({username})",
        f"🆔 الآيدي: <code>{wd['user_id']}</code>",
        f"💳 الطريقة: <b>{html.escape(label)}</b>",
        f"💵 المبلغ: <b>${starmkt_money(wd['usd_amount'])}</b>",
    ]
    if is_iqd:
        lines.append(f"🇮🇶 يعادل: <b>{int(wd['iqd_amount']):,}</b> دينار")
    lines.append(f"📍 بيانات الاستلام: <code>{html.escape(wd['destination'])}</code>")
    if footer:
        lines += ["", footer]
    return "\n".join(lines)


def _starmkt_wd_markup(wd_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ تم الدفع", callback_data=f"starmkt:wpaid:{wd_id}"),
        InlineKeyboardButton("❌ رفض وإرجاع الرصيد", callback_data=f"starmkt:wrej:{wd_id}"),
    ]])


async def notify_starmkt_withdrawal(context, wd: dict) -> bool:
    targets = []
    chat = get_starmkt_orders_chat()
    if chat is not None:
        targets.append(chat)
    if OWNER_ID and OWNER_ID not in targets:
        targets.append(OWNER_ID)
    for index, target in enumerate(targets):
        note = ""
        if index > 0 and chat is not None:
            note = "⚠️ تعذر الإرسال إلى كروب الطلبات؛ راجع إعداده من إعدادات بيع النجوم."
        try:
            await context.bot.send_message(
                target,
                _starmkt_wd_text(wd, "💸 <b>طلب سحب أرباح جديد</b>", note),
                parse_mode=ParseMode.HTML,
                reply_markup=_starmkt_wd_markup(wd["id"]),
            )
            return True
        except Exception:
            logger.exception("تعذر إرسال طلب السحب %s إلى %s", wd["id"], target)
    return False


async def _starmkt_resolve(update, context, q, wd_id: int, paid: bool, user) -> None:
    status, wd = await asyncio.to_thread(resolve_starmkt_withdrawal, wd_id, user.id, paid)
    if status == "already":
        await q.answer("ℹ️ هذا الطلب تمت معالجته مسبقاً.", show_alert=True)
        return
    if paid:
        banner, member_msg = "✅ <b>تم الدفع</b>", (
            f"✅ تم تنفيذ طلب سحبك SW-{wd['id']}\n💵 ${starmkt_money(wd['usd_amount'])} — تحقق من محفظتك/حسابك."
        )
    else:
        banner, member_msg = "❌ <b>تم الرفض وإرجاع الرصيد</b>", (
            f"❌ رُفض طلب سحبك SW-{wd['id']} وأُعيد ${starmkt_money(wd['usd_amount'])} إلى رصيدك.\n"
            "تواصل مع المالك لمعرفة السبب."
        )
    try:
        await q.edit_message_text(
            _starmkt_wd_text(wd, banner), parse_mode=ParseMode.HTML
        )
    except Exception:
        pass
    try:
        await context.bot.send_message(wd["user_id"], member_msg)
    except Exception:
        logger.exception("تعذر إشعار العضو %s بنتيجة طلب السحب", wd["user_id"])


# ───────────────────────── الدفع بالنجوم ─────────────────────────
async def starmkt_pre_checkout(update, context) -> None:
    query = update.pre_checkout_query
    try:
        payload = query.invoice_payload or ""
        sale_id = payload[len(STARMKT_PAYLOAD_PREFIX):]
        valid = (
            payload.startswith(STARMKT_PAYLOAD_PREFIX) and sale_id.isdigit()
            and query.currency == "XTR"
            and await asyncio.to_thread(
                validate_starmkt_invoice, int(sale_id), query.from_user.id, int(query.total_amount)
            )
        )
        if valid:
            await query.answer(ok=True)
        else:
            await query.answer(ok=False, error_message="انتهت صلاحية الفاتورة. أعد الطلب من البوت.")
    except Exception:
        logger.exception("خطأ في pre_checkout لبيع النجوم")
        try:
            await query.answer(ok=False, error_message="خطأ داخلي، حاول مجدداً.")
        except Exception:
            pass


async def starmkt_successful_payment(update, context) -> None:
    payment = update.message.successful_payment
    user = update.effective_user
    charge_id = payment.telegram_payment_charge_id or f"update:{update.update_id}"
    payload = payment.invoice_payload or ""
    sale_id = payload[len(STARMKT_PAYLOAD_PREFIX):]
    status, sale, balance = "invalid", None, None
    if payload.startswith(STARMKT_PAYLOAD_PREFIX) and sale_id.isdigit():
        status, sale, balance = await asyncio.to_thread(
            claim_starmkt_sale, int(sale_id), user.id, int(payment.total_amount), charge_id
        )
    if status == "claimed":
        await update.message.reply_text(
            f"✅ تم شراء {int(sale['stars']):,} نجمة منك.\n"
            f"💵 أُضيف ${starmkt_money(sale['usd_amount'])} إلى رصيدك.\n"
            f"💰 رصيدك الآن: ${starmkt_money(balance)}",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("💸 سحب الأرباح", callback_data="starmkt:wd")],
                _starmkt_back("starmkt:menu", "⭐ بيع وشراء النجوم"),
            ]),
        )
        return
    if status == "duplicate_update":
        return
    # دفعة لا تطابق طلباً صالحاً: نعيد النجوم تلقائياً أو نبلغ المالك.
    try:
        await context.bot.refund_star_payment(user_id=user.id, telegram_payment_charge_id=charge_id)
        await update.message.reply_text(
            "⚠️ تعذر ربط الدفعة بطلب صالح، وأُعيدت نجومك تلقائياً. أعد الطلب من القائمة."
        )
    except Exception:
        logger.exception("تعذر استرجاع نجوم دفعة بيع نجوم غير صالحة")
        if OWNER_ID:
            try:
                await context.bot.send_message(
                    OWNER_ID,
                    "⚠️ دفعة نجوم (بيع نجوم) لا تطابق طلباً صالحاً وتعذّر استردادها تلقائياً.\n"
                    f"المستخدم: {user.id}\nالمبلغ: {payment.total_amount}\nالعملية: {charge_id}",
                )
            except Exception:
                logger.exception("تعذر إبلاغ المالك بدفعة بيع نجوم غير صالحة")
        await update.message.reply_text("⚠️ تعذر ربط الدفعة بطلب صالح. أبلغنا المالك وسيراجعها.")


# ───────────────────────── إعدادات المالك ─────────────────────────
def _starmkt_short(value: str, limit: int = 40) -> str:
    value = str(value or "").replace("\n", " ").strip()
    return value if len(value) <= limit else value[:limit] + "…"


def _starmkt_admin_view() -> tuple:
    visible = is_starmkt_visible()
    pending = count_pending_starmkt_withdrawals()
    per_star = starmkt_usd_per_star()
    group = str(get_setting(STARMKT_ORDERS_GROUP_KEY) or "").strip()
    text = (
        "⭐ <b>إعدادات بيع وشراء النجوم</b>\n\n"
        f"⭐ سعر شراء النجمة: <b>${per_star.normalize():f}</b> (كل 100 نجمة = ${(per_star * 100).normalize():f})\n"
        f"🇮🇶 سعر الدولار: <b>{starmkt_iqd_per_usd().normalize():f}</b> دينار\n"
        f"📉 الحد الأدنى للسحب: <b>${starmkt_min_withdraw().normalize():f}</b>\n"
        f"🔢 أقصى نجوم بعملية واحدة: <b>{starmkt_max_sell():,}</b>\n"
        f"👥 كروب الطلبات: {('<code>' + html.escape(group) + '</code>') if group else 'غير مضبوط (تصل إلى خاصك)'}\n"
        f"👁 الظهور للأعضاء: {'ظاهر ✅' if visible else 'مخفي ❌'}\n"
        f"📋 طلبات سحب معلقة: {pending}"
    )
    rows = [
        [InlineKeyboardButton("✏️ رسالة القائمة", callback_data="starmkt:admin:menumsg")],
        [InlineKeyboardButton("✏️ رسالة بيع النجوم", callback_data="starmkt:admin:sellmsg"),
         InlineKeyboardButton("✏️ رسالة الشراء", callback_data="starmkt:admin:buymsg")],
        [InlineKeyboardButton("⭐ سعر النجمة", callback_data="starmkt:admin:rate"),
         InlineKeyboardButton("🇮🇶 سعر الدولار", callback_data="starmkt:admin:iqd")],
        [InlineKeyboardButton("📉 حد السحب", callback_data="starmkt:admin:min"),
         InlineKeyboardButton("🔢 أقصى نجوم", callback_data="starmkt:admin:max")],
        [InlineKeyboardButton("👥 كروب الطلبات", callback_data="starmkt:admin:group")],
        [InlineKeyboardButton(f"📋 طلبات السحب المعلقة ({pending})", callback_data="starmkt:admin:pending")],
        [InlineKeyboardButton(
            "🙈 إخفاء القسم عن الأعضاء" if visible else "👁 إظهار القسم للأعضاء",
            callback_data="starmkt:admin:toggle")],
        [InlineKeyboardButton("🔙 إعدادات المالك", callback_data="owner_settings")],
    ]
    return text, InlineKeyboardMarkup(rows)


# الحالة → (مفتاح الإعداد، نص الطلب، هل هو نص حر، )
_STARMKT_ADMIN_PROMPTS = {
    "menumsg": ("os_starmkt_menumsg", STARMKT_MENU_MSG_KEY, "✏️ أرسل رسالة القائمة الجديدة (تظهر فوق الأزرار).", "text"),
    "sellmsg": ("os_starmkt_sellmsg", STARMKT_SELL_MSG_KEY, "✏️ أرسل رسالة «بيع نجوم» الجديدة.", "text"),
    "buymsg": ("os_starmkt_buymsg", STARMKT_BUY_MSG_KEY, "✏️ أرسل رسالة «شراء نجوم» الجديدة.", "text"),
    "rate": ("os_starmkt_rate", STARMKT_USD_PER_STAR_KEY, "⭐ أرسل ما تدفعه مقابل النجمة الواحدة بالدولار (مثال: 0.01).", "decimal"),
    "iqd": ("os_starmkt_iqd", STARMKT_IQD_PER_USD_KEY, "🇮🇶 أرسل كم دينار يساوي 1$ (مثال: 1200).", "decimal"),
    "min": ("os_starmkt_min", STARMKT_MIN_WITHDRAW_KEY, "📉 أرسل الحد الأدنى للسحب بالدولار (مثال: 1).", "decimal"),
    "max": ("os_starmkt_max", STARMKT_MAX_SELL_KEY, "🔢 أرسل أقصى عدد نجوم لعملية بيع واحدة (مثال: 10000).", "int"),
    "group": ("os_starmkt_group", STARMKT_ORDERS_GROUP_KEY,
              "👥 أرسل معرّف كروب الطلبات (-100… أو @username).\nأضف البوت للكروب أولاً.", "group"),
}
_STARMKT_ADMIN_STATES = {v[0]: (k, v) for k, v in _STARMKT_ADMIN_PROMPTS.items()}


async def _starmkt_show_admin(q=None, message=None) -> None:
    text, markup = _starmkt_admin_view()
    if q is not None:
        await _starmkt_edit(q, text, markup, html_mode=True)
    elif message is not None:
        await message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def _starmkt_handle_admin_callback(update, context, q, parts: list) -> None:
    sub = parts[2] if len(parts) > 2 else ""
    if sub == "":
        context.user_data["state"] = "main_menu"
        await _starmkt_show_admin(q=q)
        return
    if sub in _STARMKT_ADMIN_PROMPTS:
        state, key, prompt, _kind = _STARMKT_ADMIN_PROMPTS[sub]
        context.user_data["state"] = state
        current = str(get_setting(key) or "").strip()
        shown = f"\n\n📌 الحالي: {_starmkt_short(current, 300)}" if current else "\n\n📌 الحالي: (الافتراضي)"
        await _starmkt_edit(
            q, f"{prompt}{shown}\n\n(أرسل «حذف» للعودة للقيمة الافتراضية)",
            InlineKeyboardMarkup([_starmkt_back("starmkt:admin")]),
        )
        return
    if sub == "toggle":
        set_setting(STARMKT_VISIBLE_KEY, "0" if is_starmkt_visible() else "1")
        await _starmkt_show_admin(q=q)
        return
    if sub == "pending":
        pending = await asyncio.to_thread(list_pending_starmkt_withdrawals)
        if not pending:
            await _starmkt_edit(q, "📋 لا توجد طلبات سحب معلقة.",
                                InlineKeyboardMarkup([_starmkt_back("starmkt:admin")]))
            return
        rows = [
            [InlineKeyboardButton(
                f"SW-{w['id']} — ${starmkt_money(w['usd_amount'])} — {w['user_id']}",
                callback_data=f"starmkt:wview:{w['id']}")]
            for w in pending
        ]
        rows.append(_starmkt_back("starmkt:admin"))
        await _starmkt_edit(q, "📋 طلبات السحب بانتظار الدفع:", InlineKeyboardMarkup(rows))
        return
    await q.answer("⚠️ أمر غير معروف.", show_alert=True)


async def _starmkt_handle_admin_text(update, context, text: str) -> bool:
    state = context.user_data.get("state", "")
    entry = _STARMKT_ADMIN_STATES.get(state)
    if not entry:
        return False
    message = update.message
    _sub, (_state, key, _prompt, kind) = entry
    back = InlineKeyboardMarkup([_starmkt_back("starmkt:admin", "🔙 إعدادات بيع النجوم")])
    value = text.strip()
    if value in {"حذف", "delete"}:
        set_setting(key, "")
    elif kind == "text":
        if len(value) > 3500:
            await message.reply_text("⚠️ الرسالة طويلة جداً (الحد 3500 حرف).", reply_markup=back)
            return True
        set_setting(key, value)
    elif kind == "decimal":
        number = starmkt_parse_decimal(value)
        if number is None or number > Decimal("1000000"):
            await message.reply_text("⚠️ أرسل رقماً موجباً صحيحاً، مثال: 0.01", reply_markup=back)
            return True
        set_setting(key, str(number.normalize()))
    elif kind == "int":
        number = starmkt_parse_stars(value)
        if number is None or number > 1000000:
            await message.reply_text("⚠️ أرسل عدداً صحيحاً موجباً.", reply_markup=back)
            return True
        set_setting(key, str(number))
    elif kind == "group":
        ref = parse_tgnum_chat_ref(value)
        if not ref:
            await message.reply_text("⚠️ لم أتعرف على الكروب. أرسل رقمه (-100…) أو @username.", reply_markup=back)
            return True
        try:
            chat = await context.bot.get_chat(int(ref) if re.fullmatch(r"-?\d+", ref) else ref)
        except Exception:
            await message.reply_text("⚠️ لا يستطيع البوت الوصول لهذا الكروب. أضفه إليه ثم أعد الإرسال.", reply_markup=back)
            return True
        set_setting(key, str(chat.id))
    context.user_data["state"] = "main_menu"
    await message.reply_text("✅ تم الحفظ.")
    await _starmkt_show_admin(message=message)
    return True


# ───────────────────────── موجّه الأزرار والنصوص ─────────────────────────
async def handle_starmkt_callback(update, context, q, data: str, user, is_owner: bool) -> bool:
    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    # أزرار المالك
    if action in {"admin", "wpaid", "wrej", "wview"}:
        if not is_owner:
            await q.answer("🚫 للمالك فقط.", show_alert=True)
            return True
        if action == "admin":
            await _starmkt_handle_admin_callback(update, context, q, parts)
            return True
        if len(parts) != 3 or not parts[2].isdigit():
            await q.answer("⚠️ طلب غير صالح.", show_alert=True)
            return True
        wd_id = int(parts[2])
        if action == "wview":
            wd = await asyncio.to_thread(get_starmkt_withdrawal, wd_id)
            if not wd:
                await q.answer("⚠️ الطلب غير موجود.", show_alert=True)
                return True
            markup = _starmkt_wd_markup(wd_id) if wd["status"] == "pending" else None
            await _starmkt_edit(q, _starmkt_wd_text(wd, "💸 <b>طلب سحب</b>"), markup, html_mode=True)
            return True
        await _starmkt_resolve(update, context, q, wd_id, action == "wpaid", user)
        return True

    if not is_owner and not is_starmkt_visible():
        await q.answer("هذا القسم غير متاح حالياً.", show_alert=True)
        return True

    if action == "menu":
        await _starmkt_show_menu(q, context)

    elif action == "sell" and len(parts) == 2:
        await _starmkt_edit(q, starmkt_sell_text(), InlineKeyboardMarkup([
            [InlineKeyboardButton("💰 قم بعملية البيع", callback_data="starmkt:sell:go")],
            _starmkt_back(),
        ]))

    elif action == "sell" and parts[2] == "go":
        context.user_data["state"] = "starmkt_await_sell_qty"
        await _starmkt_edit(
            q,
            f"⭐ أرسل عدد النجوم التي تريد بيعها (من 1 إلى {starmkt_max_sell():,}):",
            InlineKeyboardMarkup([_starmkt_back("starmkt:sell", "🔙 إلغاء")]),
        )

    elif action == "buy":
        await _starmkt_edit(q, starmkt_buy_text(), InlineKeyboardMarkup(
            contact_owner_row() + [_starmkt_back()]
        ))

    elif action == "wd" and len(parts) == 2:
        await _starmkt_show_withdraw_methods(q, context, user)

    elif action == "wd" and parts[2] == "m" and len(parts) == 4 and parts[3] in STARMKT_WD_METHODS:
        method = parts[3]
        balance = await asyncio.to_thread(starmkt_get_balance, user.id)
        minimum = starmkt_min_withdraw()
        if balance < minimum:
            await _starmkt_show_withdraw_methods(q, context, user)
            return True
        label, _kind, is_iqd = STARMKT_WD_METHODS[method]
        context.user_data.update({"state": "starmkt_await_wd_amount", "starmkt_wd_method": method})
        note = f"\n🇮🇶 كل $1 = {starmkt_iqd_per_usd().normalize():f} دينار" if is_iqd else ""
        await _starmkt_edit(
            q,
            f"💳 الطريقة: {label}\n💰 رصيدك: ${starmkt_money(balance)}{note}\n\n"
            f"💵 أرسل المبلغ الذي تريد سحبه بالدولار فقط (الحد الأدنى ${minimum.normalize():f}):",
            InlineKeyboardMarkup([_starmkt_back("starmkt:wd", "🔙 تغيير الطريقة")]),
        )

    elif action == "wd" and parts[2] == "ok":
        method = context.user_data.get("starmkt_wd_method")
        usd = context.user_data.get("starmkt_wd_usd")
        dest = context.user_data.get("starmkt_wd_dest")
        if (
            context.user_data.get("state") != "starmkt_confirm_wd"
            or method not in STARMKT_WD_METHODS or not usd or not dest
        ):
            await _starmkt_edit(q, "⚠️ انتهت صلاحية الطلب. ابدأ من جديد.",
                                InlineKeyboardMarkup([_starmkt_back()]))
            return True
        usd = Decimal(str(usd))
        iqd = starmkt_iqd(usd, starmkt_iqd_per_usd()) if STARMKT_WD_METHODS[method][2] else 0
        context.user_data["state"] = "main_menu"
        for key in ("starmkt_wd_method", "starmkt_wd_usd", "starmkt_wd_dest"):
            context.user_data.pop(key, None)
        status, wd, new_balance = await asyncio.to_thread(
            create_starmkt_withdrawal, user, method, dest, usd, iqd
        )
        if status != "ok":
            await _starmkt_edit(q, "⚠️ رصيدك غير كافٍ لهذا السحب.",
                                InlineKeyboardMarkup([_starmkt_back()]))
            return True
        notified = await notify_starmkt_withdrawal(context, wd)
        if not notified:
            logger.error("طلب سحب %s لم يصل لأي جهة؛ يظهر في الطلبات المعلقة", wd["id"])
        await _starmkt_edit(
            q,
            f"✅ تم استلام طلب السحب SW-{wd['id']}\n"
            f"💵 ${starmkt_money(usd)} — سيُراجَع وتصلك رسالة عند التنفيذ.\n"
            f"💰 رصيدك المتبقي: ${starmkt_money(new_balance)}",
            InlineKeyboardMarkup([_starmkt_back("main_menu", "🔙 القائمة الرئيسية")]),
        )

    elif action == "wd" and parts[2] == "cancel":
        await _starmkt_show_menu(q, context)

    else:
        await q.answer("⚠️ أمر غير معروف.", show_alert=True)
    return True


async def handle_starmkt_text(update, context, text: str) -> bool:
    user = update.effective_user
    is_owner = user.id == OWNER_ID
    state = context.user_data.get("state", "")
    message = update.message

    if state.startswith("os_starmkt_"):
        return await _starmkt_handle_admin_text(update, context, text) if is_owner else True

    if not state.startswith("starmkt_"):
        return False
    if not is_owner and not is_starmkt_visible():
        context.user_data["state"] = "main_menu"
        return True

    if state == "starmkt_await_sell_qty":
        stars = starmkt_parse_stars(text)
        limit = starmkt_max_sell()
        if stars is None or stars > limit:
            await message.reply_text(
                f"⚠️ أرسل عدداً صحيحاً من النجوم بين 1 و{limit:,}.",
                reply_markup=InlineKeyboardMarkup([_starmkt_back("starmkt:sell", "🔙 إلغاء")]),
            )
            return True
        await _starmkt_send_sell_invoice(update, context, user, stars)
        return True

    if state == "starmkt_await_wd_amount":
        method = context.user_data.get("starmkt_wd_method")
        if method not in STARMKT_WD_METHODS:
            context.user_data["state"] = "main_menu"
            return True
        cancel = InlineKeyboardMarkup([_starmkt_back("starmkt:wd", "🔙 تغيير الطريقة")])
        usd = starmkt_parse_decimal(text, max_places=2)
        minimum = starmkt_min_withdraw()
        if usd is None:
            await message.reply_text("⚠️ أرسل المبلغ بالدولار فقط، مثال: 1 أو 2.5", reply_markup=cancel)
            return True
        if usd < minimum:
            await message.reply_text(f"⚠️ الحد الأدنى للسحب ${minimum.normalize():f}.", reply_markup=cancel)
            return True
        balance = await asyncio.to_thread(starmkt_get_balance, user.id)
        if usd > balance:
            await message.reply_text(
                f"⚠️ رصيدك ${starmkt_money(balance)} فقط. أرسل مبلغاً أقل.", reply_markup=cancel
            )
            return True
        context.user_data["starmkt_wd_usd"] = str(usd)
        context.user_data["state"] = "starmkt_await_wd_dest"
        kind = STARMKT_WD_METHODS[method][1]
        await message.reply_text(_STARMKT_DEST_PROMPTS[kind], reply_markup=cancel)
        return True

    if state == "starmkt_await_wd_dest":
        method = context.user_data.get("starmkt_wd_method")
        usd = context.user_data.get("starmkt_wd_usd")
        if method not in STARMKT_WD_METHODS or not usd:
            context.user_data["state"] = "main_menu"
            return True
        kind = STARMKT_WD_METHODS[method][1]
        dest = starmkt_validate_destination(kind, text)
        if dest is None:
            await message.reply_text(
                "⚠️ البيانات غير صالحة.\n" + _STARMKT_DEST_PROMPTS[kind],
                reply_markup=InlineKeyboardMarkup([_starmkt_back("starmkt:wd", "🔙 تغيير الطريقة")]),
            )
            return True
        context.user_data["starmkt_wd_dest"] = dest
        context.user_data["state"] = "starmkt_confirm_wd"
        await message.reply_text(
            _starmkt_withdraw_summary(method, Decimal(str(usd)), dest),
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ تأكيد السحب", callback_data="starmkt:wd:ok"),
                 InlineKeyboardButton("❌ إلغاء", callback_data="starmkt:wd:cancel")],
            ]),
        )
        return True

    return False
