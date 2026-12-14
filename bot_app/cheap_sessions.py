"""أرخص الجلسات / أرخص الحسابات — قسم داخل «أرقام تلي لكل دول العالم».

خياران: جلسات بدون 2FA (7 نجمات للجلسة) وجلسات مع 2FA (4 نجمات للجلسة)،
والأسعار قابلة للتعديل من إعدادات أرقام تلي. يرسل العضو عدد الجلسات، فتصله فاتورة
نجوم (XTR) بالمجموع، وعند نجاح الدفع يصل المالك (أو كروب الطلبات) الطلب كاملاً
ليسلّمه يدوياً. الجلسات غير مضمونة بأي شكل بعد البيع.
"""

from . import shared as _shared
globals().update({key: value for key, value in vars(_shared).items() if not key.startswith("__")})

CHEAPSESS_PAYLOAD_PREFIX = "cheapsess:"
CHEAPSESS_MAX_QTY = 100

# النوع → (الاسم، مفتاح السعر، السعر الافتراضي بالنجوم، رمز الـpayload)
CHEAPSESS_KINDS = {
    "no2fa": ("🔓 جلسات بدون 2FA", "cheapsess_price_no2fa", 7, "n"),
    "2fa": ("🔐 جلسات مع 2FA (تم تفعيل التحقق بخطوتين)", "cheapsess_price_2fa", 4, "t"),
}
_CHEAPSESS_CODE_TO_KIND = {v[3]: k for k, v in CHEAPSESS_KINDS.items()}

_CHEAPSESS_DISCLAIMER = (
    "⚠️ <b>تنبيه مهم</b>\n"
    "الجلسات <b>غير مضمونة</b>. نحن لا نضمن أي شيء يخص الجلسات: لا الرقم ولا الحساب ولا بقاءه "
    "ولا أي استخدام له. بعد بيع الجلسة وتسليمها ينتهي كل شيء بيننا وبينك."
)


def cheapsess_price(kind: str) -> int:
    _label, key, default, _code = CHEAPSESS_KINDS[kind]
    raw = str(get_setting(key) or "").strip()
    return int(raw) if re.fullmatch(r"\d{1,6}", raw) and int(raw) > 0 else default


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
            "💎 <b>أرخص الجلسات / أرخص الحسابات</b>\n\nاختر نوع الجلسات:",
            InlineKeyboardMarkup([
                [InlineKeyboardButton(CHEAPSESS_KINDS["2fa"][0], callback_data="tgnum:cheap:2fa")],
                [InlineKeyboardButton(CHEAPSESS_KINDS["no2fa"][0], callback_data="tgnum:cheap:no2fa")],
                _cheapsess_back("tgnum:start", "🔙 رجوع"),
            ]),
        )
        return True
    if sub in CHEAPSESS_KINDS:
        label = CHEAPSESS_KINDS[sub][0]
        price = cheapsess_price(sub)
        context.user_data["cheapsess_kind"] = sub
        await _cheapsess_edit(
            q,
            f"{html.escape(label)}\n\n"
            "نبيع لك جلسات تليجرام.\n"
            f"💰 سعر الجلسة الواحدة: <b>{price} نجمة</b>\n"
            "🌍 جلسات لكل الدول.\n\n"
            f"{_CHEAPSESS_DISCLAIMER}",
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
            f"💰 سعر الجلسة: <b>{cheapsess_price(kind)} نجمة</b>\n\n"
            f"🔢 أرسل عدد الجلسات المطلوبة (من 1 إلى {CHEAPSESS_MAX_QTY}):",
            InlineKeyboardMarkup([_cheapsess_back(f"tgnum:cheap:{kind}", "🔙 إلغاء")]),
        )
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
        kind = "no2fa" if state.endswith("no2fa") else "2fa"
        back = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 إعدادات أرقام تلي", callback_data="tgnum:admin")]])
        value = text.strip()
        key = CHEAPSESS_KINDS[kind][1]
        if value in {"حذف", "delete"}:
            set_setting(key, "")
        else:
            qty = starmkt_parse_stars(value)
            if qty is None or qty > 100000:
                await message.reply_text("⚠️ أرسل عدداً صحيحاً موجباً من النجوم، مثال: 7", reply_markup=back)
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
    price = cheapsess_price(kind)
    total = qty * price
    context.user_data["state"] = "main_menu"
    label = CHEAPSESS_KINDS[kind][0]
    try:
        await context.bot.send_invoice(
            chat_id=user.id,
            title=f"{qty} جلسة تليجرام"[:32],
            description=f"{label} — {qty} × {price} نجمة = {total} نجمة. الجلسات غير مضمونة."[:255],
            payload=_cheapsess_payload(kind, qty, user.id),
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice("جلسات", int(total))],
        )
    except Exception:
        logger.exception("تعذر إرسال فاتورة أرخص الجلسات للمستخدم %s", user.id)
        await message.reply_text(
            "⚠️ تعذر إنشاء الفاتورة الآن. جرّب عدداً أقل أو أعد المحاولة بعد قليل.",
            reply_markup=InlineKeyboardMarkup([_cheapsess_back(f"tgnum:cheap:{kind}")]),
        )
        return True
    await message.reply_text(
        f"🧾 الطلب: {qty} جلسة × {price} نجمة = <b>{total} نجمة</b>\n"
        "ادفع الفاتورة أعلاه وسيصل طلبك للمالك لتسليمك الجلسات.",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([_cheapsess_back(f"tgnum:cheap:{kind}")]),
    )
    return True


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
    label = CHEAPSESS_KINDS[kind][0]
    username = f"@{html.escape(user.username)}" if getattr(user, "username", None) else "—"
    owner_text = (
        "🛒 <b>طلب جلسات جديد (مدفوع)</b>\n\n"
        f"📦 النوع: <b>{html.escape(label)}</b>\n"
        f"🔢 العدد: <b>{qty}</b>\n"
        f"💰 المدفوع: <b>{int(payment.total_amount)} نجمة</b>\n"
        f"👤 العضو: {html.escape(user.full_name or '')} ({username})\n"
        f"🆔 الآيدي: <code>{user.id}</code>\n"
        f"🧾 معرّف العملية: <code>{html.escape(charge_id)}</code>"
    )
    targets = []
    chat = get_tgnum_orders_chat()
    if chat is not None:
        targets.append(chat)
    if OWNER_ID and OWNER_ID not in targets:
        targets.append(OWNER_ID)
    delivered = False
    for target in targets:
        try:
            await context.bot.send_message(target, owner_text, parse_mode=ParseMode.HTML)
            delivered = True
            break
        except Exception:
            logger.exception("تعذر إرسال طلب أرخص الجلسات إلى %s", target)
    if not delivered:
        logger.error("طلب جلسات مدفوع لم يصل لأي جهة: %s", owner_text)
    await update.message.reply_text(
        "✅ تم استلام دفعتك وإرسال طلبك للمالك.\n"
        f"📦 {qty} × {label}\n"
        "سيتم تسليمك الجلسات قريباً. تذكّر أن الجلسات غير مضمونة.",
        reply_markup=InlineKeyboardMarkup(contact_owner_row() + [_cheapsess_back("main_menu", "🔙 القائمة الرئيسية")]),
    )
