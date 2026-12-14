import ast
import re
import unittest
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).parents[1]
SRC = ROOT / "bot_app" / "star_market.py"


def _helpers():
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    wanted = {
        "starmkt_parse_decimal", "starmkt_parse_stars", "starmkt_stars_to_usd",
        "starmkt_money", "starmkt_iqd", "starmkt_validate_destination",
        "_ARABIC_DIGITS", "STARMKT_WD_METHODS",
    }
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            nodes.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in wanted for t in node.targets
        ):
            nodes.append(node)
    ns = {
        "re": re, "Decimal": Decimal, "InvalidOperation": InvalidOperation,
        "ROUND_DOWN": ROUND_DOWN, "ROUND_HALF_UP": ROUND_HALF_UP,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SRC), "exec"), ns)
    return ns


class StarMarketTests(unittest.TestCase):
    def test_hundred_stars_is_one_dollar_by_default(self):
        h = _helpers()
        usd = h["starmkt_stars_to_usd"](100, Decimal("0.01"))
        self.assertEqual(usd, Decimal("1"))
        self.assertEqual(h["starmkt_iqd"](usd, Decimal("1200")), 1200)

    def test_amount_parsing_is_dollar_only_and_positive(self):
        h = _helpers()
        parse = h["starmkt_parse_decimal"]
        self.assertEqual(parse("$1"), Decimal("1"))
        self.assertEqual(parse("٢٫٥"), Decimal("2.5"))
        self.assertIsNone(parse("1200 دينار"))
        self.assertIsNone(parse("0"))
        self.assertIsNone(parse("-1"))
        self.assertIsNone(parse("1.234", max_places=2))

    def test_star_quantity_must_be_whole(self):
        parse = _helpers()["starmkt_parse_stars"]
        self.assertEqual(parse("250"), 250)
        self.assertIsNone(parse("2.5"))
        self.assertIsNone(parse("0"))

    def test_withdraw_methods_match_requested_list(self):
        methods = _helpers()["STARMKT_WD_METHODS"]
        self.assertEqual(
            set(methods), {"master", "asia", "athir", "superkey", "bnid", "bep20", "ton"}
        )
        self.assertTrue(all(methods[k][2] for k in ("master", "asia", "athir", "superkey")))
        self.assertFalse(any(methods[k][2] for k in ("bnid", "bep20", "ton")))

    def test_destination_validation(self):
        v = _helpers()["starmkt_validate_destination"]
        self.assertEqual(v("phone", "0770 123 4567"), "07701234567")
        self.assertIsNone(v("phone", "12"))
        self.assertEqual(v("card", "5555-4444-3333-2222"), "5555444433332222")
        self.assertEqual(v("binance_id", "123456789"), "123456789")
        self.assertIsNotNone(v("evm_address", "0x" + "a" * 40))
        self.assertIsNone(v("evm_address", "0x123"))
        self.assertIsNotNone(v("ton_address", "UQ" + "a" * 46))
        self.assertIsNone(v("ton_address", "short"))

    def test_wiring_in_bot(self):
        src = lambda n: (ROOT / "bot_app" / n).read_text(encoding="utf-8")
        self.assertIn('"star_market"', src("__init__.py"))
        self.assertIn("starmkt_successful_payment", src("application.py"))
        self.assertIn('data.startswith("starmkt:")', src("callbacks.py"))
        self.assertIn("handle_starmkt_text", src("messages.py"))
        self.assertIn("star_market_withdrawals", src("database.py"))
        self.assertIn("_place_starmkt_button(rows, len(referral_rows))", src("ui.py"))

    def test_withdraw_reserves_balance_atomically(self):
        text = SRC.read_text(encoding="utf-8")
        block = text.split("def create_starmkt_withdrawal", 1)[1].split("def get_starmkt_withdrawal", 1)[0]
        self.assertIn("balance_usd >= %s", block)
        self.assertLess(block.index("UPDATE star_market_balances"), block.index("INSERT INTO star_market_withdrawals"))


if __name__ == "__main__":
    unittest.main()
