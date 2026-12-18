#!/usr/bin/env python3
"""يربط الرسالة الجماعية المطوّرة بزر «📢 رسالة جماعية» الحالي دون استبدال ملفاتك.

التشغيل من جذر الريبو (فيه bot_app/):  python apply_broadcast_patch.py
يضيف أسطراً فقط إلى messages.py و payments.py و ui.py، ويحفظ .bak ويتراجع عند خطأ صياغة.
"""
import py_compile
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PKG = ROOT / "bot_app" if (ROOT / "bot_app").is_dir() else ROOT


def patch_messages(text):
    if "broadcast_report" in text:
        return text, "موجود مسبقاً"
    m = re.search(r'^([ \t]*)if is_own and state == "os_await_broadcast":[ \t]*\n', text, re.M)
    if not m:
        raise LookupError('لم أجد if is_own and state == "os_await_broadcast" في messages.py')
    i = m.group(1) + "    "
    block = (
        f"{i}from .broadcast_report import start_broadcast\n"
        f'{i}context.user_data["state"] = "main_menu"\n'
        f"{i}await start_broadcast(\n"
        f"{i}    context.bot, update.effective_chat.id, text, reply_markup=owner_settings_kb()\n"
        f"{i})\n"
        f"{i}return\n"
    )
    return text[: m.end()] + block + text[m.end():], "تم ربط الزر"


def patch_payments(text):
    if "broadcast_report" in text:
        return text, "موجود مسبقاً"
    m = re.search(r'^([ \t]*)broadcast_text = " "\.join\(context\.args\)[ \t]*\n', text, re.M)
    if not m:
        return text, "تخطّي: لم أجد أمر /broadcast (غير ضروري)"
    i = m.group(1)
    block = (
        f"{i}from .broadcast_report import start_broadcast\n"
        f"{i}await start_broadcast(context.bot, update.effective_chat.id, broadcast_text)\n"
        f"{i}return\n"
    )
    return text[: m.end()] + block + text[m.end():], "تم ربط /broadcast"


def patch_ui(text):
    """زر ثابت في لوحة إعدادات المالك الرئيسية (لا يتأثر بإخفاء الأزرار من إدارة الأزرار)."""
    start = text.find("def _owner_settings_groups_markup")
    if start < 0:
        return text, "تخطّي: لوحة الأقسام غير موجودة في ui.py"
    end = text.find("\ndef ", start + 10)
    end = len(text) if end < 0 else end
    func = text[start:end]
    if "os:broadcast" in func:
        return text, "موجود مسبقاً"
    m = re.search(r'^([ \t]*)rows\.append\(\[InlineKeyboardButton\("[^"]*", callback_data="main_menu"\)\]\)[ \t]*\n',
                  func, re.M)
    if not m:
        return text, "تخطّي: لم أجد سطر زر القائمة الرئيسية داخل لوحة الأقسام"
    row = (f'{m.group(1)}rows.append([InlineKeyboardButton("📢 رسالة جماعية", '
           f'callback_data="os:broadcast")])\n')
    func = func[: m.start()] + row + func[m.start():]
    return text[:start] + func + text[end:], "تمت إضافة زر ثابت «📢 رسالة جماعية»"


def main():
    if not (PKG / "broadcast_report.py").exists():
        sys.exit(f"✖ ضع broadcast_report.py داخل {PKG} أولاً.")
    for name, fn in (("messages.py", patch_messages), ("payments.py", patch_payments), ("ui.py", patch_ui)):
        path = PKG / name
        if not path.exists():
            sys.exit(f"✖ الملف غير موجود: {path}")
        original = path.read_text(encoding="utf-8")
        try:
            patched, note = fn(original)
        except LookupError as exc:
            sys.exit(f"✖ {name}: {exc}")
        if patched != original:
            shutil.copy2(path, str(path) + ".bak")
            path.write_text(patched, encoding="utf-8")
            try:
                py_compile.compile(str(path), doraise=True)
            except py_compile.PyCompileError as exc:
                shutil.copy2(str(path) + ".bak", path)
                sys.exit(f"✖ {name}: فشل فحص الصياغة وتم التراجع: {exc}")
        print(f"✔ {name}: {note}")
    print("\nتم. انشر التعديلات.")


if __name__ == "__main__":
    main()
