"""أرخص الجلسات / أرخص الحسابات — قسم داخل «أرقام تلي لكل دول العالم».

خياران: جلسات بدون 2FA (8 نجمات للجلسة) وجلسات مع 2FA (5 نجمات للجلسة)،
والأسعار قابلة للتعديل من إعدادات أرقام تلي. يرسل العضو عدد الجلسات، فتصله فاتورة
نجوم (XTR) بالمجموع أو يدفع بالجواهر من رصيده، ويمكنه شحن رصيده بالعملات الرقمية
عبر التواصل مع المالك. عند نجاح الدفع يصل المالك (أو كروب الطلبات) الطلب كاملاً
ليسلّمه يدوياً. الجلسات غير مضمونة بأي شكل بعد البيع.
"""

from . import shared as _shared
globals().update({key: value for key, value in vars(_shared).items() if not key.startswith("__")})

from decimal import Decimal, ROUND_CEILING

CHEAPSESS_PAYLOAD_PREFIX = "cheapsess:"
CHEAPSESS_MAX_QTY = 100

# النوع → (الاسم، مفتاح السعر، السعر الافتراضي بالنجوم، رمز الـpayload)
CHEAPSESS_KINDS = {
    "no2fa": ("🔓 جلسات بدون 2FA", "cheapsess_price_no2fa", 7, "n"),
    "2fa": ("🔐 جلسات مع 2FA (تم تفعيل التحقق بخطوتين)", "cheapsess_price_2fa", 4, "t"),
    "ready": ("📱 رقم تليجرام جاهز", "cheapsess_price_ready", 15, "r"),
}
_CHEAPSESS_CODE_TO_KIND = {v[3]: k for k, v in CHEAPSESS_KINDS.items()}

_CHEAPSESS_DISCLAIMER = (
    "⚠️ <b>تنبيه مهم</b>\n"
    "الجلسات <b>غير مضمونة</b>. نحن لا نضمن أي شيء يخص الجلسات: لا الرقم ولا الحساب ولا بقاءه "
    "ولا أي استخدام له. بعد بيع الجلسة وتسليمها ينتهي كل شيء بيننا وبينك."
)


def _cheapsess_unit(kind: str) -> tuple:
    """(المفرد، الجمع) للمنتج."""
    return ("رقم", "أرقام") if kind == "ready" else ("جلسة", "جلسات")


def _cheapsess_disclaimer(kind: str) -> str:
    if kind == "ready":
        return "⚠️ الرقم غير مضمون."
    return _CHEAPSESS_DISCLAIMER


def cheapsess_price(kind: str) -> int:
    _label, key, default, _code = CHEAPSESS_KINDS[kind]
    raw = str(get_setting(key) or "").strip()
    return int(raw) if re.fullmatch(r"\d{1,6}", raw) and int(raw) > 0 else default


def cheapsess_total_jewels(total_stars: int) -> int:
    """يحوّل مجموع النجوم إلى جواهر بنسبة أسعار صرف أرقام تلي (الافتراضي 1 نجمة = 1 جوهرة)."""
    try:
        value = Decimal(int(total_stars)) * tgnum_jewels_rate() / tgnum_stars_rate()
        return max(1, int(value.to_integral_value(rounding=ROUND_CEILING)))
    except Exception:
        return int(total_stars)


def _cheapsess_crypto_note() -> str:
    return (
        "💰 يمكنك أيضاً شحن رصيدك (الجواهر) عن طريق العملات الرقمية: تواصل مع المالك "
        "وسيضيف لك الرصيد."
    )


def _cheapsess_back(target: str = "tgnum:cheap", label: str = "🔙 رجوع") -> list:
    return [InlineKeyboardButton(label, callback_data=target)]


def _cheapsess_parse_qty(text: str):
    raw = str(text or "").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")).strip()
    if not re.fullmatch(r"\d{1,4}", raw):
        return None
    qty = int(raw)
    return qty if 1 <= qty <= CHEAPSESS_MAX_QTY else None


def _cheapsess_payload(kind: str, qty: int, user_id: int) -> str:
    return f"{CHEAPSESS_PAYLOAD_PREFIX}{CHEAPSESS_KINDS[kind][3]}:{int(qty)}:{int(user_id)}"


def _cheapsess_parse_payload(payload: str):
    """يعيد (النوع، العدد، آيدي العضو) أو None."""
    parts = str(payload or "").split(":")
    if len(parts) != 4 or parts[0] != CHEAPSESS_PAYLOAD_PREFIX.rstrip(":"):
        return None
    kind = _CHEAPSESS_CODE_TO_KIND.get(parts[1])
    if kind is None or not parts[2].isdigit() or not parts[3].isdigit():
        return None
    qty = int(parts[2])
    if not 1 <= qty <= CHEAPSESS_MAX_QTY:
        return None
    return kind, qty, int(parts[3])


async def _cheapsess_edit(q, text: str, markup=None) -> None:
    try:
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
    except Exception as exc:
        if "not modified" in str(exc).lower():
            return
        try:
            await q.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        except Exception:
            logger.exception("تعذر عرض شاشة أرخص الجلسات")


async def cheapsess_handle_callback(update, context, q, parts: list) -> bool:
    """يعالج tgnum:cheap و tgnum:cheap:<kind>. يعيد True إن عالج الزر."""
    sub = parts[2] if len(parts) > 2 else ""
    if context.user_data.get("state") == "tgnum_cs_qty":
        context.user_data["state"] = "main_menu"
    if sub == "":
        context.user_data.pop("cheapsess_kind", None)
        await _cheapsess_edit(
            q,
            "💎 <b>أرخص الأرقام والجلسات</b>\n\nاختر ما تريد:",
            InlineKeyboardMarkup([
                [InlineKeyboardButton(CHEAPSESS_KINDS["2fa"][0], callback_data="tgnum:cheap:2fa")],
                [InlineKeyboardButton(CHEAPSESS_KINDS["no2fa"][0], callback_data="tgnum:cheap:no2fa")],
                [InlineKeyboardButton(CHEAPSESS_KINDS["ready"][0], callback_data="tgnum:cheap:ready")],
                _cheapsess_back("main_menu", "🔙 القائمة الرئيسية"),
            ]),
        )
        return True
    if sub in CHEAPSESS_KINDS:
        label = CHEAPSESS_KINDS[sub][0]
        price = cheapsess_price(sub)
        context.user_data["cheapsess_kind"] = sub
        if sub == "ready":
            body = (
                "رقم تليجرام تسجيل دخول.\n"
                f"💰 سعر الرقم الواحد: <b>{price} نجمة</b>\n"
                "💳 الدفع بالنجوم أو بالجواهر.\n"
                f"{_cheapsess_crypto_note()}\n\n"
                f"{_cheapsess_disclaimer(sub)}"
            )
        else:
            body = (
                "نبيع لك جلسات تليجرام.\n"
                f"💰 سعر الجلسة الواحدة: <b>{price} نجمة</b>\n"
                "🌍 جلسات لكل الدول.\n"
                "💳 الدفع بالنجوم أو بالجواهر.\n"
                f"{_cheapsess_crypto_note()}\n\n"
                f"{_cheapsess_disclaimer(sub)}"
            )
        await _cheapsess_edit(
            q,
            f"{html.escape(label)}\n\n{body}",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("🛒 شراء", callback_data=f"tgnum:cheap:buy:{sub}")],
                _cheapsess_back(),
            ] + contact_owner_row()),
        )
        return True
    if sub == "buy" and len(parts) == 4 and parts[3] in CHEAPSESS_KINDS:
        kind = parts[3]
        context.user_data["cheapsess_kind"] = kind
        context.user_data["state"] = "tgnum_cs_qty"
        await _cheapsess_edit(
            q,
            f"{html.escape(CHEAPSESS_KINDS[kind][0])}\n"
            f"💰 السعر: <b>{cheapsess_price(kind)} نجمة</b> للواحد\n\n"
            f"🔢 أرسل العدد المطلوب من {_cheapsess_unit(kind)[1]} (من 1 إلى {CHEAPSESS_MAX_QTY}):",
            InlineKeyboardMarkup([_cheapsess_back(f"tgnum:cheap:{kind}", "🔙 إلغاء")]),
        )
        return True
    if sub == "pay" and len(parts) == 4 and parts[3] in {"stars", "jewels"}:
        await _cheapsess_pay(update, context, q, parts[3], q.from_user)
        return True
    await q.answer("⚠️ أمر غير معروف.", show_alert=True)
    return True


async def cheapsess_handle_text(update, context, text: str) -> bool:
    user = update.effective_user
    state = context.user_data.get("state", "")
    message = update.message

    if state.startswith("os_tgnum_cs_"):
        if user.id != OWNER_ID:
            return True
        kind = {"no2fa": "no2fa", "ready": "ready"}.get(state.rsplit("_", 1)[-1], "2fa")
        back = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 إعدادات أرقام تلي", callback_data="tgnum:admin")]])
        value = text.strip()
        key = CHEAPSESS_KINDS[kind][1]
        if value in {"حذف", "delete"}:
            set_setting(key, "")
        else:
            qty = starmkt_parse_stars(value)
            if qty is None or qty > 100000:
                await message.reply_text("⚠️ أرسل عدداً صحيحاً موجباً من النجوم، مثال: 8", reply_markup=back)
                return True
            set_setting(key, str(qty))
        context.user_data["state"] = "main_menu"
        await message.reply_text("✅ تم الحفظ.", reply_markup=back)
        return True

    if state != "tgnum_cs_qty":
        return False
    kind = context.user_data.get("cheapsess_kind")
    if kind not in CHEAPSESS_KINDS:
        context.user_data["state"] = "main_menu"
        return True
    cancel = InlineKeyboardMarkup([_cheapsess_back(f"tgnum:cheap:{kind}", "🔙 إلغاء")])
    qty = _cheapsess_parse_qty(text)
    if qty is None:
        await message.reply_text(
            f"⚠️ أرسل عدداً صحيحاً من 1 إلى {CHEAPSESS_MAX_QTY}.", reply_markup=cancel
        )
        return True
    context.user_data["state"] = "main_menu"
    context.user_data["cheapsess_order"] = {"kind": kind, "qty": qty}
    await message.reply_text(
        _cheapsess_pay_text(kind, qty, await asyncio.to_thread(_cheapsess_jewel_balance, user.id)),
        parse_mode=ParseMode.HTML,
        reply_markup=_cheapsess_pay_markup(kind, qty),
    )
    return True


def _cheapsess_jewel_balance(user_id: int):
    try:
        with db_conn() as c:
            row = c.execute("SELECT jewels FROM users WHERE user_id=%s", (user_id,)).fetchone()
        return row["jewels"] if row else 0
    except Exception:
        logger.exception("تعذر قراءة رصيد الجواهر")
        return 0


def _cheapsess_pay_text(kind: str, qty: int, balance) -> str:
    price = cheapsess_price(kind)
    total = qty * price
    return (
        f"🧾 <b>تأكيد الطلب</b>\n\n"
        f"📦 {html.escape(CHEAPSESS_KINDS[kind][0])}\n"
        f"🔢 العدد: <b>{qty}</b>\n"
        f"⭐ بالنجوم: <b>{total:,}</b>  ({qty} × {price})\n"
        f"💎 بالجواهر: <b>{cheapsess_total_jewels(total):,}</b>  (رصيدك: {fmt_jewel_amount(balance)})\n\n"
        "اختر طريقة الدفع.\n"
        f"{_cheapsess_crypto_note()}\n\n"
        f"{_cheapsess_disclaimer(kind)}"
    )


def _cheapsess_pay_markup(kind: str, qty: int) -> InlineKeyboardMarkup:
    total = qty * cheapsess_price(kind)
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"⭐ الدفع بالنجوم — {total:,}", callback_data="tgnum:cheap:pay:stars")],
        [InlineKeyboardButton(f"💎 الدفع بالجواهر — {cheapsess_total_jewels(total):,}", callback_data="tgnum:cheap:pay:jewels")],
        _cheapsess_back(f"tgnum:cheap:{kind}", "🔙 إلغاء"),
    ] + contact_owner_row())


def pay_cheapsess_with_jewels(user, kind: str, qty: int, jewels: int) -> tuple:
    """يخصم الجواهر ويسجّل القيد في معاملة واحدة. يعيد (الحالة، الرصيد المتبقي)."""
    amount = int(jewels)
    if amount <= 0:
        return "invalid", None
    with db_conn() as c:
        updated = c.execute(
            """
            UPDATE users SET jewels=COALESCE(jewels,0)-%s
            WHERE user_id=%s AND COALESCE(jewels,0)>=%s
            RETURNING jewels
            """,
            (amount, user.id, amount),
        ).fetchone()
        if not updated:
            return "insufficient", None
        c.execute(
            "INSERT INTO jewel_transactions (user_id,amount,transaction_type,reference) "
            "VALUES (%s,%s,'spend',%s)",
            (user.id, -amount, f"cheapsess:{kind}:{qty}"),
        )
    return "paid", updated["jewels"]


async def _cheapsess_notify_owner(context, user, kind: str, qty: int, paid_text: str, ref: str) -> bool:
    label = CHEAPSESS_KINDS[kind][0]
    username = f"@{html.escape(user.username)}" if getattr(user, "username", None) else "—"
    owner_text = (
        "🛒 <b>طلب جديد (مدفوع) — أرخص الأرقام والجلسات</b>\n\n"
        f"📦 النوع: <b>{html.escape(label)}</b>\n"
        f"🔢 العدد: <b>{qty}</b>\n"
        f"💰 المدفوع: <b>{html.escape(paid_text)}</b>\n"
        f"👤 العضو: {html.escape(user.full_name or '')} ({username})\n"
        f"🆔 الآيدي: <code>{user.id}</code>\n"
        f"🧾 المرجع: <code>{html.escape(ref)}</code>"
    )
    targets = []
    chat = get_tgnum_orders_chat()
    if chat is not None:
        targets.append(chat)
    if OWNER_ID and OWNER_ID not in targets:
        targets.append(OWNER_ID)
    for target in targets:
        try:
            await context.bot.send_message(target, owner_text, parse_mode=ParseMode.HTML)
            return True
        except Exception:
            logger.exception("تعذر إرسال طلب أرخص الجلسات إلى %s", target)
    logger.error("طلب جلسات مدفوع لم يصل لأي جهة: %s", owner_text)
    return False


def _cheapsess_done_text(kind: str, qty: int) -> str:
    return (
        "✅ تم استلام دفعتك وإرسال طلبك للمالك.\n"
        f"📦 {qty} × {CHEAPSESS_KINDS[kind][0]}\n"
        f"سيتم تسليمك {_cheapsess_unit(kind)[1]} قريباً. تذكّر أنها غير مضمونة."
    )


async def _cheapsess_pay(update, context, q, method: str, user) -> None:
    order = context.user_data.get("cheapsess_order") or {}
    kind, qty = order.get("kind"), order.get("qty")
    if kind not in CHEAPSESS_KINDS or not isinstance(qty, int) or not 1 <= qty <= CHEAPSESS_MAX_QTY:
        await _cheapsess_edit(q, "⚠️ انتهت صلاحية الطلب. ابدأ من جديد.",
                              InlineKeyboardMarkup([_cheapsess_back()]))
        return
    total = qty * cheapsess_price(kind)
    label = CHEAPSESS_KINDS[kind][0]
    if method == "stars":
        try:
            await context.bot.send_invoice(
                chat_id=user.id,
                title=f"{qty} {_cheapsess_unit(kind)[0]} تليجرام"[:32],
                description=f"{label} — {qty} × {cheapsess_price(kind)} نجمة = {total} نجمة. غير مضمون."[:255],
                payload=_cheapsess_payload(kind, qty, user.id),
                provider_token="",
                currency="XTR",
                prices=[LabeledPrice("جلسات", int(total))],
            )
        except Exception:
            logger.exception("تعذر إرسال فاتورة أرخص الجلسات للمستخدم %s", user.id)
            await q.answer("⚠️ تعذر إنشاء الفاتورة الآن. حاول بعد قليل.", show_alert=True)
            return
        await q.answer("🧾 أُرسلت فاتورة النجوم، أكمل الدفع منها.", show_alert=True)
        return
    jewels = cheapsess_total_jewels(total)
    status, balance = await asyncio.to_thread(pay_cheapsess_with_jewels, user, kind, qty, jewels)
    if status == "insufficient":
        await _cheapsess_edit(
            q,
            f"❌ رصيدك من الجواهر غير كافٍ. المطلوب {jewels:,} جوهرة.\n\n{_cheapsess_crypto_note()}",
            InlineKeyboardMarkup([_cheapsess_back(f"tgnum:cheap:{kind}")] + contact_owner_row()),
        )
        return
    if status != "paid":
        await q.answer("⚠️ تعذر إتمام الدفع. حاول لاحقاً.", show_alert=True)
        return
    context.user_data.pop("cheapsess_order", None)
    await _cheapsess_notify_owner(
        context, user, kind, qty, f"{jewels:,} جوهرة", f"jewels:{user.id}:{int(time.time())}"
    )
    await _cheapsess_edit(
        q, _cheapsess_done_text(kind, qty),
        InlineKeyboardMarkup(contact_owner_row() + [_cheapsess_back("main_menu", "🔙 القائمة الرئيسية")]),
    )


async def cheapsess_pre_checkout(update, context) -> None:
    query = update.pre_checkout_query
    try:
        parsed = _cheapsess_parse_payload(query.invoice_payload)
        valid = False
        if parsed and query.currency == "XTR":
            kind, qty, uid = parsed
            valid = uid == query.from_user.id and int(query.total_amount) == qty * cheapsess_price(kind)
        if valid:
            await query.answer(ok=True)
        else:
            await query.answer(ok=False, error_message="انتهت صلاحية الفاتورة (تغيّر السعر). أعد الطلب من البوت.")
    except Exception:
        logger.exception("خطأ في pre_checkout لأرخص الجلسات")
        try:
            await query.answer(ok=False, error_message="خطأ داخلي، حاول مجدداً.")
        except Exception:
            pass


async def cheapsess_successful_payment(update, context) -> None:
    payment = update.message.successful_payment
    user = update.effective_user
    charge_id = payment.telegram_payment_charge_id or f"update:{update.update_id}"
    parsed = _cheapsess_parse_payload(payment.invoice_payload)
    try:
        from .owner_details import record_star_income
        record_star_income(payment, user)
    except Exception:
        logger.exception("تعذر تسجيل دخل نجوم أرخص الجلسات")
    if not parsed or parsed[2] != user.id:
        logger.error("دفعة أرخص الجلسات بـ payload غير صالح: %s (%s)", payment.invoice_payload, charge_id)
        if OWNER_ID:
            try:
                await context.bot.send_message(
                    OWNER_ID,
                    "⚠️ دفعة نجوم لأرخص الجلسات بـ payload غير صالح.\n"
                    f"المستخدم: {user.id}\nالمبلغ: {payment.total_amount}\nالعملية: {charge_id}",
                )
            except Exception:
                logger.exception("تعذر إبلاغ المالك بدفعة أرخص الجلسات غير الصالحة")
        await update.message.reply_text("⚠️ تعذر ربط الدفعة بطلب صالح. أبلغنا المالك وسيراجعها.")
        return
    kind, qty, _uid = parsed
    await _cheapsess_notify_owner(
        context, user, kind, qty, f"{int(payment.total_amount)} نجمة", charge_id
    )
    context.user_data.pop("cheapsess_order", None)
    await update.message.reply_text(
        _cheapsess_done_text(kind, qty),
        reply_markup=InlineKeyboardMarkup(contact_owner_row() + [_cheapsess_back("main_menu", "🔙 القائمة الرئيسية")]),
    )
