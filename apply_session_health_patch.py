#!/usr/bin/env python3
"""يطبّق ميزة «فحص صلاحية الجلسات» على ملفاتك الحالية دون استبدالها.

التشغيل من جذر الريبو (الذي فيه bot.py و bot_app/):
    python apply_session_health_patch.py

- يعدّل 4 ملفات فقط بإضافة أسطر (ولا يلمس __init__.py).
- يحفظ نسخة .bak قبل كل تعديل، ويتراجع تلقائياً إن فشل فحص الصياغة.
- آمن لإعادة التشغيل: لا يكرر التعديل.
"""
import py_compile
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PKG = ROOT / "bot_app" if (ROOT / "bot_app").is_dir() else ROOT

NEW_COLUMNS = [
    "session_expired_at TIMESTAMPTZ",
    "session_fail_count INTEGER DEFAULT 0",
    "session_next_check_at TIMESTAMPTZ",
    "session_last_checked_at TIMESTAMPTZ",
    "session_fail_reason TEXT",
]


def patch_database(text):
    if "session_fail_count" in text:
        return text, "موجود مسبقاً"
    pattern = re.compile(
        r'^(?P<line>[ \t]*"ALTER TABLE number_stock ADD COLUMN IF NOT EXISTS '
        r'(?:sale_excluded|last_authorized)[^"\n]*",?[ \t]*)$',
        re.M,
    )
    m = None
    for m in pattern.finditer(text):
        pass  # آخر تطابق
    if not m:
        raise LookupError("لم أجد سطر ALTER TABLE number_stock في database.py")
    line = m.group("line")
    indent = re.match(r"[ \t]*", line).group(0)
    base = line if line.rstrip().endswith(",") else line.rstrip() + ","
    added = "".join(
        f'\n{indent}"ALTER TABLE number_stock ADD COLUMN IF NOT EXISTS {col}",'
        for col in NEW_COLUMNS
    )
    return text[: m.start()] + base + added + text[m.end():], "تمت إضافة 5 أعمدة"


def patch_ui(text):
    if "os:session_health" in text:
        return text, "موجود مسبقاً"
    start = text.find("def account_info_kb")
    if start < 0:
        raise LookupError("لم أجد account_info_kb في ui.py")
    m = re.compile(r'^([ \t]*)\[InlineKeyboardButton\([^\n]*callback_data="owner_settings"',
                   re.M).search(text, start)
    if not m:
        raise LookupError("لم أجد زر «إعدادات المالك» داخل account_info_kb")
    indent = m.group(1)
    row = (f'{indent}[InlineKeyboardButton("🔎 فحص صلاحية الجلسات", '
           f'callback_data="os:session_health")],\n')
    return text[: m.start()] + row + text[m.start():], "تمت إضافة الزر"


HANDLER = '''{i}if data == "os:session_health" and is_own:
{i}    from .session_health import (
{i}        SESSION_MAX_FAILED_RETRIES,
{i}        SESSION_RETRY_INTERVAL_HOURS,
{i}        start_manual_session_scan,
{i}    )
{i}    if not start_manual_session_scan(context.bot, q.message.chat_id):
{i}        await q.answer("⏳ هناك فحص جارٍ حالياً، انتظر انتهاءه.", show_alert=True)
{i}        return
{i}    await q.edit_message_text(
{i}        "🔎 *بدأ فحص صلاحية الجلسات*\\n\\n"
{i}        "يفحص البوت كل حساب أضفته ولديه جلسة، وسيصلك التقرير هنا عند الانتهاء.\\n\\n"
{i}        f"• الجلسة المنتهية يحاول البوت فتحها كل {{SESSION_RETRY_INTERVAL_HOURS}} ساعة.\\n"
{i}        f"• بعد {{SESSION_MAX_FAILED_RETRIES}} محاولات فاشلة متتالية يُحذف الحساب "
{i}        "نهائياً بكل بياناته.\\n"
{i}        "• انقطاع الشبكة المؤقت لا يُحتسب كفشل.",
{i}        parse_mode=ParseMode.MARKDOWN,
{i}        reply_markup=InlineKeyboardMarkup([
{i}            [InlineKeyboardButton("🔙 معلومات الحسابات", callback_data="os:account_info")],
{i}        ]),
{i}    )
{i}    return

'''


def patch_callbacks(text):
    if "os:session_health" in text:
        return text, "موجود مسبقاً"
    m = re.search(r'^([ \t]*)if data == "os:(?:account_statuses|scan_readable_accounts)" and is_own:',
                  text, re.M)
    if not m:
        raise LookupError("لم أجد معالج os:account_statuses في callback_groups_02.py")
    block = HANDLER.format(i=m.group(1))
    return text[: m.start()] + block + text[m.start():], "تمت إضافة معالج الزر"


def patch_application(text):
    if "session_health_daily_job" in text:
        return text, "موجود مسبقاً"
    m = re.search(r'^([ \t]*)app\.job_queue\.run_repeating\([^\n]*\n', text, re.M)
    # آخر استدعاء run_repeating أحادي السطر داخل if app.job_queue
    last = None
    for last in re.finditer(r'^([ \t]*)app\.job_queue\.run_repeating\([^\n]*\)\n', text, re.M):
        pass
    if not last:
        raise LookupError("لم أجد app.job_queue.run_repeating في application.py")
    i = last.group(1)
    block = (
        f"{i}from .session_health import session_health_daily_job\n"
        f"{i}app.job_queue.run_repeating(session_health_daily_job, interval=3600, first=150)\n"
    )
    return text[: last.end()] + block + text[last.end():], "تمت إضافة المهمة الدورية"


PATCHES = [
    ("database.py", patch_database),
    ("ui.py", patch_ui),
    ("callback_groups_02.py", patch_callbacks),
    ("application.py", patch_application),
]


def main():
    if not (PKG / "session_health.py").exists():
        sys.exit(f"✖ ضع session_health.py داخل {PKG} أولاً.")
    results = []
    for name, fn in PATCHES:
        path = PKG / name
        if not path.exists():
            sys.exit(f"✖ الملف غير موجود: {path}")
        original = path.read_text(encoding="utf-8")
        try:
            patched, note = fn(original)
        except LookupError as exc:
            sys.exit(f"✖ {name}: {exc}. لم يُعدَّل أي شيء بعد هذا الملف.")
        if patched != original:
            shutil.copy2(path, str(path) + ".bak")
            path.write_text(patched, encoding="utf-8")
            try:
                py_compile.compile(str(path), doraise=True)
            except py_compile.PyCompileError as exc:
                shutil.copy2(str(path) + ".bak", path)
                sys.exit(f"✖ {name}: فشل فحص الصياغة وتم التراجع: {exc}")
        results.append((name, note))
    for name, note in results:
        print(f"✔ {name}: {note}")
    print("\nتم. انشر التعديلات وجرّب الزر على بضعة حسابات أولاً.")


if __name__ == "__main__":
    main()
