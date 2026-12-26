# -*- coding: utf-8 -*-
"""build_note 產生器:評等規則、文字跳脫、批次不重疊、重建冪等。"""
import copy
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import build_note as bn          # noqa: E402
import validate_dashboards as vd  # noqa: E402

NOTES = sorted((ROOT / "data" / "notes").glob("*.json"))
KEEP = {"autodispo": "", "dispostat": "未列入", "instflow": "x"}


def note(code="2330"):
    return copy.deepcopy(bn.load_note(code))


class TestRatingRules(unittest.TestCase):
    def test_buy_needs_upside(self):
        n = note()
        n["price"] = 2600
        with self.assertRaisesRegex(ValueError, "偏多需上檔"):
            bn.derive(n)

    def test_buy_needs_reward_risk(self):
        n = note()
        n["stop"] = 1500
        with self.assertRaisesRegex(ValueError, "報酬風險比"):
            bn.derive(n)

    def test_hold_band(self):
        n = note()
        n["rating"] = "hold"
        with self.assertRaisesRegex(ValueError, "中性需上檔"):
            bn.derive(n)

    def test_stop_below_price(self):
        n = note()
        n["stop"] = n["price"] + 1
        with self.assertRaisesRegex(ValueError, "不低於現價"):
            bn.derive(n)

    def test_target_is_eps_times_multiple(self):
        d = bn.derive(note())
        self.assertAlmostEqual(d["target"], 148.64 * 18, delta=5)


class TestText(unittest.TestCase):
    def setUp(self):
        n = note()
        self.t = bn.Text(n, bn.derive(n))

    def test_escapes_html(self):
        self.assertEqual(self.t("<script>x</script> **重點**"), "&lt;script&gt;x&lt;/script&gt; <b>重點</b>")

    def test_unknown_placeholder_raises(self):
        with self.assertRaises(ValueError):
            self.t("{nope}")

    def test_link_is_escaped(self):
        self.assertNotIn('"onmouseover', bn.src_link("a", 'https://x/"onmouseover="y'))


class TestTick(unittest.TestCase):
    def test_tw_and_us(self):
        self.assertEqual(bn.tick(2676.2, False), 2675)
        self.assertEqual(bn.tick(28.61, False), 28.6)
        self.assertEqual(bn.tick(93.29, True), 93.5)
        self.assertEqual(bn.tick(199.4, True), 199)


class TestAllNotes(unittest.TestCase):
    def test_batches_ordered_and_above_stop(self):
        for p in NOTES:
            n = json.loads(p.read_text(encoding="utf-8"))
            if n["rating"] == "avoid":
                continue
            with self.subTest(p.stem):
                b = bn.batches(n, bn.derive(n))
                self.assertTrue(all(lo <= hi for _, lo, hi, _ in b))
                self.assertTrue(all(b[i][1] > b[i + 1][2] for i in range(2)))
                self.assertGreater(b[-1][1], n["stop"])

    def test_page_passes_validator_and_is_clean(self):
        stocks = json.loads((ROOT / "data" / "stocks.json").read_text(encoding="utf-8"))
        for p in NOTES:
            n = json.loads(p.read_text(encoding="utf-8"))
            with self.subTest(p.stem):
                d = bn.derive(n)
                meta = bn.to_meta(n, d)
                self.assertEqual(meta, stocks[p.stem])          # 登錄檔由 note 推導
                page = bn.build_page(n, d, n["price"], KEEP)
                errs = [e for e in vd.check_file(n["file"], page, meta, n["price"]) if e[0] == "ERROR"]
                self.assertEqual(errs, [])
                self.assertEqual(vd.check_private(p.stem, p.read_text(encoding="utf-8")), [])
                self.assertIsNone(re.search(r"\{\w+\}", re.sub(r"<style>.*?</style>", "", page, flags=re.S)))

    def test_sources_and_peers_present(self):
        for p in NOTES:
            n = json.loads(p.read_text(encoding="utf-8"))
            with self.subTest(p.stem):
                self.assertGreaterEqual(len(n["sources"]), 4)
                self.assertGreaterEqual(len(n["peers"]["rows"]), 3)
                self.assertTrue(all(u.startswith("https://") for _, u in n["sources"]))

    def test_batch_multiples_show_a_range(self):
        for p in NOTES:
            n = json.loads(p.read_text(encoding="utf-8"))
            if n["rating"] == "avoid":
                continue
            with self.subTest(p.stem):
                bs = bn.batches(n, bn.derive(n))
                for (_, lo, hi, _), m in zip(bs, bn.batch_mults(bs, n["anchor"]["eps"])):
                    if lo != hi:
                        a, b = m.rstrip("x").split("~")
                        self.assertNotEqual(a, b)

    def test_batch_multiples_keep_one_decimal_when_distinct(self):
        self.assertEqual(bn.batch_mults([("第一批", 95, 98, 35)], 10), ["9.5~9.8x"])
        self.assertEqual(bn.batch_mults([("第一批", 20.5, 20.8, 35)], 20.11), ["1.02~1.03x"])


if __name__ == "__main__":
    unittest.main()
