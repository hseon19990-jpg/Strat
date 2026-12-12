import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
MODULE_PATH = (
    ROOT / "bot_app" / "session_health.py"
    if (ROOT / "bot_app" / "session_health.py").exists()
    else ROOT / "session_health.py"
)


class _Result:
    def __init__(self, rows=None):
        self._rows = rows or []

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeConn:
    log = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        _FakeConn.log.append((" ".join(sql.split()), params))
        return _Result()


def _load():
    pkg = types.ModuleType("shpkg")
    pkg.__path__ = []
    db = types.ModuleType("shpkg.database")
    db.db_conn = lambda: _FakeConn()
    shared = types.ModuleType("shpkg.shared")
    shared.OWNER_ID = 1
    shared.TELEGRAM_API_ID = "1"
    shared.TELEGRAM_API_HASH = "h"
    import logging
    shared.logger = logging.getLogger("test")
    # الاختبارات لا تتصل بـ Telegram: نستبدل telethon بنسخ فارغة.
    tl = types.ModuleType("telethon")
    tl.TelegramClient = object
    tls = types.ModuleType("telethon.sessions")
    tls.StringSession = object
    sys.modules.update({
        "shpkg": pkg, "shpkg.database": db, "shpkg.shared": shared,
        "telethon": tl, "telethon.sessions": tls,
    })
    spec = importlib.util.spec_from_file_location("shpkg.session_health", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["shpkg.session_health"] = module
    spec.loader.exec_module(module)
    return module


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class AuthKeyUnregisteredError(Exception):
    pass


class FloodWaitError(Exception):
    pass


class ClassificationTests(unittest.TestCase):
    def test_dead_and_transient_errors(self):
        mod = _load()
        self.assertEqual(mod.classify_session_error(AuthKeyUnregisteredError()), mod.INVALID)
        self.assertEqual(
            mod.classify_session_error(RuntimeError("SESSION_REVOKED")), mod.INVALID
        )
        self.assertEqual(mod.classify_session_error(FloodWaitError("wait 30")), mod.UNKNOWN)
        self.assertEqual(mod.classify_session_error(asyncio.TimeoutError()), mod.UNKNOWN)
        self.assertEqual(mod.classify_session_error(ConnectionError("net")), mod.UNKNOWN)


class ProcessAccountTests(unittest.TestCase):
    def setUp(self):
        _FakeConn.log = []
        self.mod = _load()
        self.purged = []

        async def _purge(row):
            self.purged.append(row["id"])
            return True

        async def _no_recovery(*_a, **_k):
            return False

        self.mod.purge_account_completely = _purge
        self.mod.attempt_session_recovery = _no_recovery

    def _row(self, **extra):
        base = {"id": 7, "phone_number": "+100", "session_string": "s",
                "session_expired_at": None, "session_fail_count": 0}
        base.update(extra)
        return base

    def _probe(self, status):
        async def probe(_s):
            return status, "x"
        self.mod.probe_session = probe

    def test_valid_session_clears_countdown(self):
        self._probe(self.mod.VALID)
        res = run(self.mod.process_account(self._row(session_expired_at="t"), manual=True))
        self.assertEqual(res["outcome"], "recovered")
        self.assertTrue(any("session_expired_at=NULL" in sql for sql, _ in _FakeConn.log))

    def test_new_expired_session_starts_countdown_without_counting(self):
        self._probe(self.mod.INVALID)
        res = run(self.mod.process_account(self._row(), manual=True))
        self.assertEqual(res["outcome"], "expired_new")
        self.assertEqual(self.purged, [])
        self.assertTrue(any("last_authorized=FALSE" in sql for sql, _ in _FakeConn.log))

    def test_manual_press_never_advances_counter(self):
        self._probe(self.mod.INVALID)
        row = self._row(session_expired_at="t", session_fail_count=6)
        res = run(self.mod.process_account(row, manual=True))
        self.assertEqual(res["outcome"], "expired_waiting")
        self.assertEqual(self.purged, [])
        self.assertFalse(any("session_fail_count=COALESCE" in sql for sql, _ in _FakeConn.log))

    def test_transient_error_never_counts_or_deletes(self):
        self._probe(self.mod.UNKNOWN)
        row = self._row(session_expired_at="t", session_fail_count=6)
        res = run(self.mod.process_account(row, manual=False))
        self.assertEqual(res["outcome"], "unknown")
        self.assertEqual(self.purged, [])

    def test_daily_failure_advances_then_seventh_purges(self):
        self._probe(self.mod.INVALID)
        counts = iter([3, 7])

        def advance(_row, _reason):
            return next(counts)

        self.mod._advance_countdown = advance
        row = self._row(session_expired_at="t")
        res = run(self.mod.process_account(row, manual=False))
        self.assertEqual((res["outcome"], res["fail_count"]), ("expired_retry", 3))
        self.assertEqual(self.purged, [])
        res = run(self.mod.process_account(row, manual=False))
        self.assertEqual((res["outcome"], res["fail_count"]), ("purged", 7))
        self.assertEqual(self.purged, [7])

    def test_recovery_prevents_countdown(self):
        self._probe(self.mod.INVALID)

        async def recovered(*_a, **_k):
            return True

        self.mod.attempt_session_recovery = recovered
        res = run(self.mod.process_account(self._row(), manual=False))
        self.assertEqual(res["outcome"], "recovered")
        self.assertEqual(self.purged, [])


class PurgeTests(unittest.TestCase):
    def test_purge_deletes_main_row_last_and_covers_related_tables(self):
        _FakeConn.log = []
        mod = _load()

        async def _noop(_s):
            return None

        mod._best_effort_log_out = _noop
        ok = run(mod.purge_account_completely(
            {"id": 9, "phone_number": "+201", "session_string": "s"}
        ))
        self.assertTrue(ok)
        statements = [sql for sql, _ in _FakeConn.log]
        self.assertIn("DELETE FROM number_stock WHERE id=%s", statements[-1])
        joined = "\n".join(statements)
        for table in (
            "raksh_channel_memberships", "raksh_execution_usage", "raksh_order_items",
            "account_name_assignments", "account_bio_assignments",
            "account_username_assignments", "account_media_assignments",
            "supervisor_accounts", "account_buyback_offers", "number_star_purchases",
        ):
            self.assertIn(table, joined)
        # صيغ الرقم مع/بدون + تُغطّى
        variants = next(p for sql, p in _FakeConn.log if "raksh_channel_memberships" in sql)[0]
        self.assertEqual(set(variants), {"+201", "201"})


class ReportTests(unittest.TestCase):
    def test_daily_report_silent_when_nothing_notable(self):
        mod = _load()
        self.assertIsNone(mod.build_daily_report([{"outcome": "unknown", "phone": "1"}]))

    def test_manual_report_lists_expired_with_progress(self):
        mod = _load()
        text = mod.build_manual_report([
            {"outcome": "valid", "phone": "1", "fail_count": 0},
            {"outcome": "expired_new", "phone": "+2", "fail_count": 0},
        ])
        self.assertIn("+2", text)
        self.assertIn("0/7", text)


if __name__ == "__main__":
    unittest.main()
