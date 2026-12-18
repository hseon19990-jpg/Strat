import asyncio
import importlib.util
import logging
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
MODULE = ROOT / "bot_app" / "broadcast_report.py"
if not MODULE.exists():
    MODULE = ROOT / "broadcast_report.py"

USERS = [1, 2, 3, 4, 5, 6]   # 1 = المالك


class _Res:
    def fetchall(self):
        return [{"user_id": u} for u in USERS]


class _Conn:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *_a, **_k):
        return _Res()


def _load():
    pkg = types.ModuleType("bcpkg")
    pkg.__path__ = []
    db = types.ModuleType("bcpkg.database")
    db.db_conn = lambda: _Conn()
    sh = types.ModuleType("bcpkg.shared")
    sh.OWNER_ID = 1
    sh.logger = logging.getLogger("t")
    tg = types.ModuleType("telegram")
    tgc = types.ModuleType("telegram.constants")
    tgc.ParseMode = types.SimpleNamespace(HTML="HTML")
    sys.modules.update({"bcpkg": pkg, "bcpkg.database": db, "bcpkg.shared": sh,
                        "telegram": tg, "telegram.constants": tgc})
    spec = importlib.util.spec_from_file_location("bcpkg.broadcast_report", MODULE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["bcpkg.broadcast_report"] = mod
    spec.loader.exec_module(mod)
    mod.SEND_DELAY_SECONDS = 0
    return mod


class RetryAfter(Exception):
    def __init__(self, s):
        super().__init__("flood")
        self.retry_after = s


class Msg:
    async def edit_text(self, *_a, **_k):
        pass


class FakeBot:
    def __init__(self, behavior):
        self.behavior = behavior
        self.sent = []
        self.docs = []
        self.calls = {}

    async def send_message(self, chat_id, text, **kw):
        if "parse_mode" in kw:   # رسالة للمستخدمين
            self.calls[chat_id] = self.calls.get(chat_id, 0) + 1
            err = self.behavior(chat_id, self.calls[chat_id])
            if err:
                raise err
        else:
            self.sent.append(text)
        return Msg()

    async def send_document(self, chat_id, doc, caption=None):
        self.docs.append(doc.read().decode())


def run(c):
    return asyncio.new_event_loop().run_until_complete(c)


class T(unittest.TestCase):
    def test_classification(self):
        m = _load()
        self.assertEqual(m.classify_send_error(Exception("Forbidden: bot was blocked by the user"))[0], m.BLOCKED)
        self.assertEqual(m.classify_send_error(Exception("user is deactivated"))[0], m.UNAVAILABLE)
        self.assertEqual(m.classify_send_error(Exception("Can't parse entities: x"))[0], m.PARSE_ERROR)
        cat, wait = m.classify_send_error(RetryAfter(3))
        self.assertGreater(wait, 3)

    def test_full_report_and_file(self):
        m = _load()

        def behavior(uid, n):
            if uid == 3:
                return Exception("Forbidden: bot was blocked by the user")
            if uid == 4:
                return Exception("Forbidden: user is deactivated")
            if uid == 5:
                return RetryAfter(0) if n == 1 else None   # ينجح بعد إعادة المحاولة
            if uid == 6:
                return Exception("weird failure")
            return None

        bot = FakeBot(behavior)
        run(m.run_broadcast(bot, 99, "hello"))
        report = [s for s in bot.sent if "تقرير" in s][0]
        self.assertIn("إجمالي المستخدمين: 6", report)
        self.assertIn("وصلت: 3 (50.0%)", report)       # المالك + 2 + 5
        self.assertIn("حظروا البوت (لم تصلهم): 1", report)
        self.assertIn("غير متاحة (لم تصلهم): 1", report)
        self.assertIn("أخرى: 1", report)
        self.assertEqual(len(bot.docs), 1)
        self.assertIn("3", bot.docs[0])
        self.assertIn("6", bot.docs[0])

    def test_bad_html_aborts_before_anyone(self):
        m = _load()
        bot = FakeBot(lambda uid, n: Exception("Can't parse entities: bad") if uid == 1 else None)
        run(m.run_broadcast(bot, 99, "<b>oops"))
        self.assertTrue(any("غير صالح" in s for s in bot.sent))
        self.assertEqual({k for k in bot.calls if k != 1}, set())


if __name__ == "__main__":
    unittest.main()
