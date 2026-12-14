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

# إعدادات «شراء النجوم»
STARMKT_BUY_USD_PER_100_KEY = "starmkt_buy_usd_per_100"
STARMKT_BUY_IQD_PER_STAR_KEY = "starmkt_buy_iqd_per_star"
STARMKT_BUY_MIN_STARS_KEY = "starmkt_buy_min_stars"
STARMKT_BUY_TON_PRICE_KEY = "starmkt_buy_ton_price_usd"
STARMKT_BUY_TON_AUTO_KEY = "starmkt_buy_ton_price_auto"
STARMKT_BUY_TON_AUTO_AT_KEY = "starmkt_buy_ton_price_auto_at"
STARMKT_TON_AUTO_MAX_AGE = 3600        # أقصى عمر للسعر التلقائي (ثانية) قبل اعتباره قديماً
STARMKT_TON_REFRESH_SECONDS = 60       # كل كم ثانية يُحدَّث السعر
STARMKT_BUY_BNID_KEY = "starmkt_buy_binance_id"
STARMKT_BUY_BEP20_KEY = "starmkt_buy_bep20_address"
STARMKT_BUY_TON_ADDR_KEY = "starmkt_buy_ton_address"
STARMKT_BUY_MASTER_KEY = "starmkt_buy_master_id"

DEFAULT_STARMKT_BUY_USD_PER_100 = Decimal("1.7")   # كل 100 نجمة = 1.7$
DEFAULT_STARMKT_BUY_IQD_PER_STAR = Decimal("30")   # كل نجمة = 30 دينار
DEFAULT_STARMKT_BUY_MIN_STARS = 50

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

# قواعد السحب لكل طريقة: (الحد الأدنى بالدولار، الخطوة أو None)
# step=None يعني أي مبلغ بخطوة 0.01؛ وإلا يجب أن يكون المبلغ من مضاعفات الخطوة فقط.
STARMKT_WD_RULES = {
    "asia": (Decimal("0.8"), Decimal("0.8")),   # آسيا سيل: مضاعفات 0.8 فقط
    "athir": (Decimal("0.8"), Decimal("0.8")),  # أثير: مضاعفات 0.8 فقط
    "superkey": (Decimal("0.8"), None),         # سوبر كي: من 0.8 فأكثر بأي مبلغ
}
STARMKT_WD_DEFAULT_RULE = (Decimal("0.5"), None)  # ماستر + USDT/TON وبقية الطرق: من 0.5 فأكثر


def starmkt_wd_rule(method: str) -> tuple:
    return STARMKT_WD_RULES.get(method, STARMKT_WD_DEFAULT_RULE)


def starmkt_wd_amount_error(method: str, usd: Decimal):
    """يعيد نص الخطأ إن كان المبلغ مخالفاً لقواعد الطريقة، وإلا None."""
    minimum, step = starmkt_wd_rule(method)
    if usd < minimum:
        return f"⚠️ الحد الأدنى للسحب بهذه الطريقة ${minimum.normalize():f}."
    if step is not None and (usd % step) != 0:
        examples = " ، ".join(f"{(step * n).normalize():f}" for n in (1, 2, 3))
        return (
            f"⚠️ هذه الطريقة تقبل مضاعفات {step.normalize():f}$ فقط.\n"
            f"مثال: {examples}"
        )
    return None


def starmkt_wd_rule_text(method: str) -> str:
    minimum, step = starmkt_wd_rule(method)
    text = f"الحد الأدنى ${minimum.normalize():f}"
    if step is not None:
        text += f" (مضاعفات {step.normalize():f}$ فقط)"
    return text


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


def starmkt_dec_str(number) -> str:
    """نص عشري عادي بلا صيغة علمية (Decimal('1500').normalize() يعطي '1.5E+3')."""
    return format(Decimal(number).normalize(), "f")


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
    raw = get_setting(key)
    value = starmkt_parse_decimal(raw)
    if value is None:
        # قيم محفوظة سابقاً بصيغة علمية مثل 1.5E+3 (كانت تُهمل فيعود السعر الافتراضي)
        try:
            candidate = Decimal(str(raw or "").strip())
            if candidate.is_finite() and candidate > 0:
                value = candidate
        except InvalidOperation:
            value = None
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
    return custom or "🛒 شراء النجوم\n\nاختر طريقة الدفع 👇"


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


def _starmkt_insufficient_markup(back_target: str = "starmkt:menu") -> InlineKeyboardMarkup:
    """زر التواصل مع المالك فقط (وإن لم يُضبط رابط التواصل يظهر زر رجوع كي لا تُغلق الشاشة)."""
    rows = contact_owner_row()
    return InlineKeyboardMarkup(rows or [_starmkt_back(back_target)])


async def _starmkt_show_withdraw_methods(q, context, user) -> None:
    context.user_data["state"] = "main_menu"
    balance = await asyncio.to_thread(starmkt_get_balance, user.id)
    head = f"💸 سحب الأرباح\n\n💰 رصيدك: ${starmkt_money(balance)}\n\n"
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
        "📉 حدود السحب: آسيا/أثير $0.8 بمضاعفات 0.8 فقط، سوبر كي $0.8، والبقية (ماستر والعملات الرقمية) $0.5\n"
        f"🛒 شراء النجوم: كل 100 نجمة = ${(starmkt_buy_usd_per_star() * 100).normalize():f} | "
        f"{starmkt_buy_iqd_per_star().normalize():f} دينار للنجمة | الحد الأدنى {starmkt_buy_min_stars():,} نجمة\n"
        f"💎 سعر TON: {('$' + format(starmkt_buy_ton_price().normalize(), 'f')) if starmkt_buy_ton_price() else 'غير متوفر'} "
        f"({'يدوي 📌' if _starmkt_decimal_setting(STARMKT_BUY_TON_PRICE_KEY, Decimal(0)) > 0 else 'تلقائي 🔄'})\n"
        f"📬 العناوين: Binance {'✅' if starmkt_buy_address('bnid') else '❌'} | BEP20 {'✅' if starmkt_buy_address('bep20') else '❌'} | "
        f"TON {'✅' if starmkt_buy_address('ton') else '❌'} | ماستر {'✅' if starmkt_buy_address('master') else '❌'}\n"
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
        [InlineKeyboardButton("💱 سعر 100 نجمة (شراء)", callback_data="starmkt:admin:b100"),
         InlineKeyboardButton("🇮🇶 سعر النجمة بالدينار", callback_data="starmkt:admin:biqd")],
        [InlineKeyboardButton("📉 حد الشراء (نجوم)", callback_data="starmkt:admin:bmin"),
         InlineKeyboardButton("💎 سعر TON", callback_data="starmkt:admin:bton")],
        [InlineKeyboardButton("🟡 Binance ID", callback_data="starmkt:admin:bbnid"),
         InlineKeyboardButton("🟡 BEP20", callback_data="starmkt:admin:bbep")],
        [InlineKeyboardButton("💎 عنوان TON", callback_data="starmkt:admin:bnton"),
         InlineKeyboardButton("💳 ID الماستر", callback_data="starmkt:admin:bmast")],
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
    "b100": ("os_starmkt_b100", STARMKT_BUY_USD_PER_100_KEY, "💱 أرسل سعر بيع 100 نجمة للأعضاء بالدولار (مثال: 1.7).", "decimal"),
    "biqd": ("os_starmkt_biqd", STARMKT_BUY_IQD_PER_STAR_KEY, "🇮🇶 أرسل سعر النجمة الواحدة بالدينار (مثال: 30).", "decimal"),
    "bmin": ("os_starmkt_bmin", STARMKT_BUY_MIN_STARS_KEY, "📉 أرسل الحد الأدنى لعدد النجوم عند الشراء (مثال: 50).", "int"),
    "bton": ("os_starmkt_bton", STARMKT_BUY_TON_PRICE_KEY, "💎 السعر يتحدث تلقائياً كل دقيقة. أرسل رقماً فقط إن أردت تثبيت سعر يدوي (مثال: 1.3)، أو «حذف» للعودة للتحديث التلقائي.", "decimal"),
    "bbnid": ("os_starmkt_bbnid", STARMKT_BUY_BNID_KEY, "🟡 أرسل Binance ID الخاص بك لاستلام الدفع.", "text"),
    "bbep": ("os_starmkt_bbep", STARMKT_BUY_BEP20_KEY, "🟡 أرسل عنوان محفظة BEP20 الخاص بك.", "text"),
    "bnton": ("os_starmkt_bnton", STARMKT_BUY_TON_ADDR_KEY, "💎 أرسل عنوان/رابط محفظة TON الخاص بك.", "text"),
    "bmast": ("os_starmkt_bmast", STARMKT_BUY_MASTER_KEY, "💳 أرسل ID الماستر الخاص بك لاستلام الدفع.", "text"),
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
        set_setting(key, starmkt_dec_str(number))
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



# ───────────────────────── شراء النجوم ─────────────────────────
# مفتاح الطريقة: (الاسم، مفتاح عنوان الاستلام في الإعدادات، العملة)
STARMKT_BUY_METHODS = {
    "bnid": ("🟡 Binance ID", STARMKT_BUY_BNID_KEY, "usdt"),
    "bep20": ("🟡 BEP20", STARMKT_BUY_BEP20_KEY, "usdt"),
    "master": ("💳 ماستر كارد", STARMKT_BUY_MASTER_KEY, "iqd"),
    "ton": ("💎 TON", STARMKT_BUY_TON_ADDR_KEY, "ton"),
}
_STARMKT_BUY_STATES = {
    "starmkt_buy_amount", "starmkt_buy_txid", "starmkt_buy_sender",
    "starmkt_buy_shot", "starmkt_buy_target",
}


def starmkt_buy_usd_per_star() -> Decimal:
    return _starmkt_decimal_setting(STARMKT_BUY_USD_PER_100_KEY, DEFAULT_STARMKT_BUY_USD_PER_100) / 100


def starmkt_buy_iqd_per_star() -> Decimal:
    return _starmkt_decimal_setting(STARMKT_BUY_IQD_PER_STAR_KEY, DEFAULT_STARMKT_BUY_IQD_PER_STAR)


def starmkt_buy_min_stars() -> int:
    value = starmkt_parse_stars(get_setting(STARMKT_BUY_MIN_STARS_KEY))
    return value if value else DEFAULT_STARMKT_BUY_MIN_STARS


def starmkt_buy_ton_price():
    """سعر TON بالدولار: يدوي إن ضبطه المالك (يتجاوز التلقائي)، وإلا آخر سعر تلقائي حديث."""
    manual = _starmkt_decimal_setting(STARMKT_BUY_TON_PRICE_KEY, Decimal(0))
    if manual > 0:
        return manual
    auto = starmkt_parse_decimal(get_setting(STARMKT_BUY_TON_AUTO_KEY), max_places=12)
    try:
        updated = float(get_setting(STARMKT_BUY_TON_AUTO_AT_KEY) or 0)
    except (TypeError, ValueError):
        updated = 0
    if auto is not None and (time.time() - updated) <= STARMKT_TON_AUTO_MAX_AGE:
        return auto
    return None


def starmkt_fetch_ton_price_usd():
    """يجلب سعر TON/USDT الحالي من Binance، وإن فشل فمن CoinGecko. يعيد Decimal أو None."""
    sources = (
        ("https://api.binance.com/api/v3/ticker/price", {"symbol": "TONUSDT"}, lambda d: d["price"]),
        ("https://api.coingecko.com/api/v3/simple/price",
         {"ids": "the-open-network", "vs_currencies": "usd"},
         lambda d: d["the-open-network"]["usd"]),
    )
    for url, params, pick in sources:
        try:
            resp = requests.get(url, params=params, timeout=10)
            resp.raise_for_status()
            price = Decimal(str(pick(resp.json())))
            if price.is_finite() and Decimal("0.01") < price < Decimal("10000"):
                return price
        except Exception:
            logger.warning("تعذر جلب سعر TON من %s", url)
    return None


def starmkt_refresh_ton_price() -> bool:
    price = starmkt_fetch_ton_price_usd()
    if price is None:
        return False
    set_setting(STARMKT_BUY_TON_AUTO_KEY, starmkt_dec_str(price.quantize(Decimal("0.0001"), ROUND_HALF_UP)))
    set_setting(STARMKT_BUY_TON_AUTO_AT_KEY, str(time.time()))
    return True


async def starmkt_refresh_ton_price_job(context) -> None:
    """مهمة دورية: تحدّث سعر TON تلقائياً."""
    try:
        await asyncio.to_thread(starmkt_refresh_ton_price)
    except Exception:
        logger.exception("فشل تحديث سعر TON التلقائي")


def starmkt_buy_address(method: str) -> str:
    return str(get_setting(STARMKT_BUY_METHODS[method][1]) or "").strip()


def starmkt_buy_stars_for(method: str, amount: Decimal) -> int:
    """عدد النجوم التي يغطيها المبلغ المحوَّل (يُقرَّب للأسفل)."""
    currency = STARMKT_BUY_METHODS[method][2]
    if currency == "iqd":
        return int((amount / starmkt_buy_iqd_per_star()).to_integral_value(ROUND_DOWN))
    usd = amount
    if currency == "ton":
        price = starmkt_buy_ton_price()
        if price is None:
            return 0
        usd = amount * price
    return int((usd / starmkt_buy_usd_per_star()).to_integral_value(ROUND_DOWN))


def starmkt_buy_parse_target(value: str):
    """يوزر (@name) أو آيدي رقمي، أو None."""
    text = str(value or "").translate(_ARABIC_DIGITS).strip()
    text = re.sub(r"^https?://t\.me/", "", text).strip("/")
    if re.fullmatch(r"\d{5,15}", text):
        return text
    if re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{3,31}", text):
        return "@" + text.lstrip("@")
    return None


def starmkt_buy_info_text(method: str) -> str:
    """التعريفة والحد الأدنى وتنبيه الرسوم — تُعرض قبل خطوات الدفع."""
    currency = STARMKT_BUY_METHODS[method][2]
    min_stars = starmkt_buy_min_stars()
    lines = []
    if currency == "iqd":
        per_star = starmkt_buy_iqd_per_star()
        lines += [
            f"💱 كل {per_star.normalize():f} دينار = نجمة واحدة (كل 100 نجمة = {int(per_star * 100):,} دينار)",
            f"📉 الحد الأدنى للشحن: {min_stars:,} نجمة = {int(per_star * min_stars):,} دينار",
        ]
    else:
        per_star = starmkt_buy_usd_per_star()
        lines += [
            f"💱 كل 100 نجمة = ${(per_star * 100).normalize():f}",
            f"📉 الحد الأدنى للشحن: {min_stars:,} نجمة = ${(per_star * min_stars).normalize():f}",
        ]
        if currency == "ton":
            price = starmkt_buy_ton_price()
            if price is not None:
                per100 = (per_star * 100 / price).quantize(Decimal("0.0001"), ROUND_HALF_UP)
                lines += [
                    f"💎 سعر TON حالياً: ${price.normalize():f} (يتغير السعر ويتغير معه المبلغ المطلوب)",
                    f"💎 100 نجمة ≈ {per100.normalize():f} TON بالسعر الحالي",
                ]
    lines.append("⚠️ لا نتحمل أي رسوم تحويل، يجب أن يصل المبلغ إلينا كاملاً.")
    return "\n".join(lines)


def starmkt_buy_menu_prices_text() -> str:
    """الأسعار والحدود الدنيا لكل نوع دفع، تظهر على شاشة اختيار طريقة الشراء."""
    usd_star = starmkt_buy_usd_per_star()
    iqd_star = starmkt_buy_iqd_per_star()
    min_stars = starmkt_buy_min_stars()
    return (
        "🟡 USDT / TON وبقية العملات الرقمية:\n"
        f"⭐ سعر 100 نجمة = ${(usd_star * 100).normalize():f}\n"
        f"📉 الحد الأدنى للشحن {min_stars:,} نجمة = ${(usd_star * min_stars).normalize():f}\n\n"
        "💳 الماستر:\n"
        f"⭐ سعر النجمة الواحدة = {iqd_star.normalize():f} دينار\n"
        f"⭐ سعر 100 نجمة = {int(iqd_star * 100):,} دينار\n"
        f"📉 الحد الأدنى للشحن {min_stars:,} نجمة = {int(iqd_star * min_stars):,} دينار\n\n"
        "⚠️ لا نتحمل أي رسوم تحويل، يجب أن يصل المبلغ إلينا كاملاً."
    )


def _starmkt_buy_contact_markup(back: str = "starmkt:buy") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([_starmkt_back(back)] + contact_owner_row())


def _starmkt_buy_menu_markup() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("🟡 شراء النجوم عن طريق USDT", callback_data="starmkt:buy:usdt")],
        [InlineKeyboardButton("💳 شراء النجوم عن طريق الماستر", callback_data="starmkt:buy:master")],
        [InlineKeyboardButton("💎 شراء النجوم عن طريق التون", callback_data="starmkt:buy:ton")],
        _starmkt_back("starmkt:menu"),
    ]
    return InlineKeyboardMarkup(rows + contact_owner_row())  # زر التواصل آخر زر


def _starmkt_buy_clear(context) -> None:
    context.user_data.pop("starmkt_buy", None)
    if str(context.user_data.get("state", "")) in _STARMKT_BUY_STATES:
        context.user_data["state"] = "main_menu"


async def _starmkt_buy_show_pay(q, context, method: str) -> None:
    label, _key, currency = STARMKT_BUY_METHODS[method]
    address = starmkt_buy_address(method)
    back = "starmkt:buy:usdt" if currency == "usdt" else "starmkt:buy"
    if not address or (currency == "ton" and starmkt_buy_ton_price() is None):
        await _starmkt_edit(q, "⚠️ هذه الطريقة غير متاحة حالياً. تواصل مع المالك.",
                            _starmkt_buy_contact_markup(back))
        return
    context.user_data["starmkt_buy"] = {"method": method}
    context.user_data["state"] = "main_menu"
    if currency == "iqd":
        action = "قم بإرسال المبلغ عبر ID الماستر التالي:"
    elif currency == "ton":
        action = "قم بتحويل المبلغ (TON) إلى العنوان التالي:"
    else:
        action = f"قم بتحويل المبلغ (USDT) عبر {label} التالي:"
    await _starmkt_edit(
        q,
        f"{starmkt_buy_info_text(method)}\n\n{action}\n<code>{html.escape(address)}</code>\n\n"
        "بعد التحويل اضغط «✅ قمت بالتحويل».",
        InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ قمت بالتحويل", callback_data="starmkt:buy:sent")],
            _starmkt_back(back),
        ] + contact_owner_row()),
        html_mode=True,
    )


async def _starmkt_buy_callback(update, context, q, parts: list, user) -> None:
    sub = parts[2] if len(parts) > 2 else ""
    if sub == "":
        _starmkt_buy_clear(context)
        await _starmkt_edit(
            q, f"{starmkt_buy_text()}\n\n{starmkt_buy_menu_prices_text()}", _starmkt_buy_menu_markup()
        )
    elif sub == "usdt":
        _starmkt_buy_clear(context)
        await _starmkt_edit(
            q, "🟡 شراء النجوم عن طريق USDT\n\nحدد طريقة الدفع:",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("Binance ID", callback_data="starmkt:buy:u:bnid"),
                 InlineKeyboardButton("BEP20", callback_data="starmkt:buy:u:bep20")],
                _starmkt_back("starmkt:buy"),
            ] + contact_owner_row()),
        )
    elif sub == "u" and len(parts) == 4 and parts[3] in {"bnid", "bep20"}:
        await _starmkt_buy_show_pay(q, context, parts[3])
    elif sub in {"master", "ton"}:
        await _starmkt_buy_show_pay(q, context, sub)
    elif sub == "sent":
        data = context.user_data.get("starmkt_buy") or {}
        method = data.get("method")
        if method not in STARMKT_BUY_METHODS:
            await _starmkt_edit(q, "⚠️ انتهت صلاحية الطلب. ابدأ من جديد.", _starmkt_buy_contact_markup())
            return
        context.user_data["state"] = "starmkt_buy_amount"
        unit = {"iqd": "بالدينار العراقي", "ton": "بعملة TON", "usdt": "بالدولار (USDT)"}[STARMKT_BUY_METHODS[method][2]]
        await _starmkt_edit(
            q, f"💵 أرسل المبلغ الذي قمت بإرساله {unit} (أرقاماً فقط):",
            InlineKeyboardMarkup([_starmkt_back("starmkt:buy", "🔙 إلغاء")] + contact_owner_row()),
        )
    else:
        await q.answer("⚠️ أمر غير معروف.", show_alert=True)


async def _starmkt_buy_notify_owner(context, user, data: dict) -> bool:
    method = data["method"]
    label, _key, currency = STARMKT_BUY_METHODS[method]
    unit = {"iqd": "دينار", "ton": "TON", "usdt": "USDT"}[currency]
    username = f"@{html.escape(user.username)}" if getattr(user, "username", None) else "—"
    lines = [
        "🛒 <b>طلب شراء نجوم جديد</b>",
        "",
        f"👤 العضو: {html.escape(user.full_name or '')} ({username})",
        f"🆔 آيدي المرسل: <code>{user.id}</code>",
        f"💳 الطريقة: <b>{html.escape(label)}</b>",
        f"💵 المبلغ المُرسَل: <b>{html.escape(str(data['amount']))} {unit}</b>",
        f"⭐ النجوم المتوقعة: <b>{int(data['stars']):,}</b>",
    ]
    if data.get("ton_price"):
        lines.append(f"💎 سعر TON وقت الطلب: <b>${html.escape(data['ton_price'])}</b>")
    if data.get("txid"):
        lines.append(f"🧾 معرّف العملية: <code>{html.escape(data['txid'])}</code>")
    if data.get("sender"):
        lines.append(f"🏷 اسم صاحب الحساب المُحوِّل: <b>{html.escape(data['sender'])}</b>")
    lines.append(f"🎯 الحساب المراد شحنه: <code>{html.escape(data['target'])}</code>")
    text = "\n".join(lines)
    targets = []
    chat = get_starmkt_orders_chat()
    if chat is not None:
        targets.append(chat)
    if OWNER_ID and OWNER_ID not in targets:
        targets.append(OWNER_ID)
    for target in targets:
        try:
            await context.bot.send_message(target, text, parse_mode=ParseMode.HTML)
            if data.get("shot_file_id"):
                try:
                    if data.get("shot_is_doc"):
                        await context.bot.send_document(target, data["shot_file_id"], caption="🖼 سكرين العملية")
                    else:
                        await context.bot.send_photo(target, data["shot_file_id"], caption="🖼 سكرين العملية")
                except Exception:
                    logger.exception("تعذر إرسال سكرين شراء النجوم إلى %s", target)
            return True
        except Exception:
            logger.exception("تعذر إرسال طلب شراء النجوم إلى %s", target)
    return False


async def _starmkt_buy_finish(update, context, user) -> None:
    data = dict(context.user_data.get("starmkt_buy") or {})
    _starmkt_buy_clear(context)
    ok = await _starmkt_buy_notify_owner(context, user, data)
    done = (
        "✅ تم إرسال طلبك للمالك، وسيتم شحن النجوم بعد المراجعة."
        if ok else "⚠️ تعذر إرسال الطلب للمالك الآن. تواصل معه مباشرة وأرسل له بيانات التحويل."
    )
    await update.message.reply_text(
        done,
        reply_markup=InlineKeyboardMarkup(contact_owner_row() + [_starmkt_back("main_menu", "🔙 القائمة الرئيسية")]),
    )


async def _starmkt_buy_ask_target(message, context) -> None:
    context.user_data["state"] = "starmkt_buy_target"
    await message.reply_text(
        "🎯 أرسل يوزر الحساب (@username) أو آيدي الحساب الذي تريد شحن النجوم له:",
        reply_markup=InlineKeyboardMarkup([_starmkt_back("starmkt:buy", "🔙 إلغاء")] + contact_owner_row()),
    )


async def _starmkt_buy_text(update, context, text: str, state: str) -> bool:
    message = update.message
    user = update.effective_user
    data = context.user_data.get("starmkt_buy") or {}
    method = data.get("method")
    if method not in STARMKT_BUY_METHODS:
        context.user_data["state"] = "main_menu"
        await message.reply_text("⚠️ انتهت صلاحية الطلب. ابدأ من جديد.", reply_markup=_starmkt_buy_contact_markup())
        return True
    cancel = InlineKeyboardMarkup([_starmkt_back("starmkt:buy", "🔙 إلغاء")] + contact_owner_row())
    currency = STARMKT_BUY_METHODS[method][2]

    if state == "starmkt_buy_amount":
        amount = starmkt_parse_decimal(text, max_places=9)
        if amount is None:
            await message.reply_text("⚠️ أرسل المبلغ أرقاماً فقط، مثال: 5 أو 1.7", reply_markup=cancel)
            return True
        stars = starmkt_buy_stars_for(method, amount)
        minimum = starmkt_buy_min_stars()
        if stars < minimum:
            await message.reply_text(
                f"⚠️ المبلغ لا يكفي للحد الأدنى ({minimum:,} نجمة).\n"
                f"المبلغ الذي أرسلته يغطي {stars:,} نجمة فقط. تواصل مع المالك لمعالجة الأمر.",
                reply_markup=cancel,
            )
            return True
        data.update({"amount": starmkt_dec_str(amount), "stars": stars})
        if currency == "ton":
            data["ton_price"] = starmkt_dec_str(starmkt_buy_ton_price())
        context.user_data["starmkt_buy"] = data
        if currency == "iqd":
            context.user_data["state"] = "starmkt_buy_sender"
            await message.reply_text(
                f"⭐ المبلغ يعادل {stars:,} نجمة.\n\n🏷 أرسل اسم الحساب الذي قام بتحويل المبلغ:",
                reply_markup=cancel,
            )
        else:
            context.user_data["state"] = "starmkt_buy_txid"
            await message.reply_text(
                f"⭐ المبلغ يعادل {stars:,} نجمة.\n\n🧾 أرسل معرّف العملية (Transaction ID):",
                reply_markup=cancel,
            )
        return True

    if state == "starmkt_buy_txid":
        txid = text.strip()
        if not (4 <= len(txid) <= 200) or "\n" in txid:
            await message.reply_text("⚠️ أرسل معرّف العملية بشكل صحيح.", reply_markup=cancel)
            return True
        data["txid"] = txid
        context.user_data["starmkt_buy"] = data
        await _starmkt_buy_ask_target(message, context)
        return True

    if state == "starmkt_buy_sender":
        sender = text.strip()
        if not (2 <= len(sender) <= 100) or "\n" in sender:
            await message.reply_text("⚠️ أرسل اسم الحساب بشكل صحيح.", reply_markup=cancel)
            return True
        data["sender"] = sender
        context.user_data["starmkt_buy"] = data
        context.user_data["state"] = "starmkt_buy_shot"
        await message.reply_text("🖼 أرسل سكرين (صورة) لعملية التحويل:", reply_markup=cancel)
        return True

    if state == "starmkt_buy_shot":
        await message.reply_text("⚠️ أرسل صورة (سكرين) العملية، وليس نصاً.", reply_markup=cancel)
        return True

    if state == "starmkt_buy_target":
        target = starmkt_buy_parse_target(text)
        if target is None:
            await message.reply_text("⚠️ أرسل يوزر صحيح (@username) أو آيدي رقمي.", reply_markup=cancel)
            return True
        data["target"] = target
        context.user_data["starmkt_buy"] = data
        await _starmkt_buy_finish(update, context, user)
        return True

    return False


async def handle_starmkt_photo(update, context) -> bool:
    """يستقبل سكرين عملية الماستر ثم يطلب يوزر/آيدي الحساب المراد شحنه."""
    if context.user_data.get("state") != "starmkt_buy_shot":
        return False
    message = update.message
    data = context.user_data.get("starmkt_buy") or {}
    if data.get("method") not in STARMKT_BUY_METHODS:
        context.user_data["state"] = "main_menu"
        return True
    if message.photo:
        data["shot_file_id"] = message.photo[-1].file_id
        data["shot_is_doc"] = False
    elif message.document and str(message.document.mime_type or "").startswith("image/"):
        data["shot_file_id"] = message.document.file_id
        data["shot_is_doc"] = True
    else:
        await message.reply_text("⚠️ أرسل صورة (سكرين) العملية.")
        return True
    context.user_data["starmkt_buy"] = data
    await _starmkt_buy_ask_target(message, context)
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
        await _starmkt_buy_callback(update, context, q, parts, user)

    elif action == "wd" and len(parts) == 2:
        await _starmkt_show_withdraw_methods(q, context, user)

    elif action == "wd" and parts[2] == "m" and len(parts) == 4 and parts[3] in STARMKT_WD_METHODS:
        method = parts[3]
        balance = await asyncio.to_thread(starmkt_get_balance, user.id)
        minimum, _step = starmkt_wd_rule(method)
        if balance < minimum:
            context.user_data["state"] = "main_menu"
            label_low = STARMKT_WD_METHODS[method][0]
            await _starmkt_edit(
                q,
                "⚠️ رصيدك أقل من الحد الأدنى المطلوب لعمليات السحب.\n\n"
                f"💳 الطريقة: {label_low}\n"
                f"💰 رصيدك: ${starmkt_money(balance)}\n"
                f"📉 {starmkt_wd_rule_text(method)}",
                _starmkt_insufficient_markup("starmkt:wd"),
            )
            return True
        label, _kind, is_iqd = STARMKT_WD_METHODS[method]
        context.user_data.update({"state": "starmkt_await_wd_amount", "starmkt_wd_method": method})
        note = f"\n🇮🇶 كل $1 = {starmkt_iqd_per_usd().normalize():f} دينار" if is_iqd else ""
        await _starmkt_edit(
            q,
            f"💳 الطريقة: {label}\n💰 رصيدك: ${starmkt_money(balance)}{note}\n"
            f"📉 {starmkt_wd_rule_text(method)}\n\n"
            "💵 أرسل المبلغ الذي تريد سحبه بالدولار فقط:",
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
            await _starmkt_edit(q, "⚠️ رصيدك غير كافٍ.", _starmkt_insufficient_markup())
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

    if state in _STARMKT_BUY_STATES:
        return await _starmkt_buy_text(update, context, text, state)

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
        if usd is None:
            await message.reply_text("⚠️ أرسل المبلغ بالدولار فقط، مثال: 1 أو 2.5", reply_markup=cancel)
            return True
        balance = await asyncio.to_thread(starmkt_get_balance, user.id)
        if usd > balance:
            context.user_data["state"] = "main_menu"
            await message.reply_text("⚠️ رصيدك غير كافٍ.", reply_markup=_starmkt_insufficient_markup("starmkt:wd"))
            return True
        error = starmkt_wd_amount_error(method, usd)
        if error:
            await message.reply_text(error, reply_markup=cancel)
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
