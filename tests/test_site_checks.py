# -*- coding: utf-8 -*-
"""股票分割換算、價位量級防呆、首頁一致性、未定義樣式、個資檢查。"""
import json
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import update_freshness as uf     # noqa: E402
import validate_dashboards as vd  # noqa: E402

META = {"name": "SanDisk", "market": "us", "file": "s.html", "analysis_date": "2026-11-13",
        "analysis_price": 885.01, "target": 1000, "stop": 800, "rating": "hold", "tags": ["記憶體"]}


def chart(rows, splits=None, symbol="SNDK"):
    """rows: [(美東日期, 收盤)];時間戳用開盤 14:30 UTC、gmtoffset −5 小時。"""
    from datetime import datetime, timezone
    ts = lambda d: int(datetime(d.year, d.month, d.day, 14, 30, tzinfo=timezone.utc).timestamp())
    r = {"meta": {"symbol": symbol, "gmtoffset": -18000}, "timestamp": [ts(d) for d, _ in rows],
         "indicators": {"quote": [{"close": [c for _, c in rows]}]}}
    if splits:
        r["events"] = {"splits": {str(ts(d)): {"date": ts(d), "numerator": a, "denominator": b} for d, a, b in splits}}
    return json.dumps({"chart": {"result": [r]}})


class TestSplit(unittest.TestCase):
    TEXT = chart([(date(2026, 12, 22), 86.3), (date(2026, 12, 23), 87.3)], [(date(2026, 11, 20), 8, 1)])

    def test_parse(self):
        self.assertEqual(uf.parse_yahoo_splits(self.TEXT, "SNDK"), [("2026-11-20", 8.0)])
        self.assertEqual(uf.parse_yahoo_splits(self.TEXT, "MU"), [])
        self.assertEqual(uf.parse_yahoo_splits("Too Many Requests", "SNDK"), [])

    def test_only_after_analysis_date(self):
        sp = [("2026-11-20", 8.0)]
        self.assertEqual(uf.split_factor(sp, "2026-11-13"), 8)
        self.assertEqual(uf.split_factor(sp, "2026-12-23"), 1)

    def test_verdict_uses_adjusted_prices(self):
        html = uf.build_verdict_html(uf.apply_split(META, 8), 110.0)
        self.assertIn("$125", html)
        self.assertIn("1 拆 8", html)
        self.assertEqual(META["target"], 1000)       # 原始登錄不變

    def test_unadjusted_shows_warning_not_percentage(self):
        html = uf.build_verdict_html(META, 91.85)
        self.assertIn("價位基準待確認", html)
        self.assertNotIn("%", html)
        self.assertEqual(uf.review_state(META, 91.85), ("drift", None))


class TestStaleSource(unittest.TestCase):
    def test_tries_next_source_when_last_bar_missing(self):
        """query1 最近一日收盤為空時,改用 query2 的完整資料。"""
        old = chart([(date(2026, 12, 21), 141.4), (date(2026, 12, 22), None)])
        new = chart([(date(2026, 12, 21), 141.4), (date(2026, 12, 22), 134.9)])
        with patch.object(uf, "us_today", return_value=date(2026, 12, 23)), \
                patch.object(uf, "fetch", side_effect=[old, new]):
            self.assertEqual(uf.fetch_us_closes(["SNDK"]), {"SNDK": ("20261222", 134.9)})

    def test_keeps_older_bar_on_holiday(self):
        old = chart([(date(2026, 12, 24), 100.0)])
        with patch.object(uf, "us_today", return_value=date(2026, 12, 26)), \
                patch.object(uf, "fetch", side_effect=[old, old, "{}"]), patch("sys.stderr"):
            self.assertEqual(uf.fetch_us_closes(["SNDK"]), {"SNDK": ("20261224", 100.0)})


class TestIndex(unittest.TestCase):
    STOCKS = {"2330": {"file": "2330-tsmc.html", "rating": "buy", "market": "twse", "analysis_date": "2026-12-24"}}
    CARD = ('<a class="item" href="2330-tsmc.html" data-code="2330" data-tags="x" data-concl="buy">'
            '<span class="date">資料 2026/12/24|製表 2026/12/24</span><span>評等:偏多</span></a>')

    def run_(self, html, exists=True):
        return vd.check_index(html, self.STOCKS, lambda f: exists)

    def test_ok(self):
        self.assertEqual(self.run_(self.CARD), [])

    def test_detects(self):
        self.assertTrue(self.run_(""))                                                  # 少卡片
        self.assertTrue(self.run_(self.CARD * 2))                                       # 重複
        self.assertTrue(self.run_(self.CARD.replace("評等:偏多", "評等:中性")))
        self.assertTrue(self.run_(self.CARD.replace('data-concl="buy"', 'data-concl="hold"')))
        self.assertTrue(self.run_(self.CARD.replace("資料 2026/12/24", "資料 2026/11/11")))
        self.assertTrue(self.run_(self.CARD, exists=False))                             # 壞連結

    def test_downstream_link_pattern(self):
        """主動式 ETF 儀表板用這個正規式取「代碼→檔名」,首頁改版不可破壞。"""
        import re
        html = (Path(__file__).parent.parent / "index.html").read_text(encoding="utf-8")
        got = {c: f for f, c in re.findall(r'href="((\d{4})-[a-z0-9-]+\.html)"', html)}
        stocks = json.loads((Path(__file__).parent.parent / "data" / "stocks.json").read_text(encoding="utf-8"))
        want = {c: v["file"] for c, v in stocks.items() if c.isdigit()}
        self.assertEqual(got, want)


class TestMarkup(unittest.TestCase):
    def test_undefined(self):
        ok = "<style>:root{--a:1}.x{color:var(--a)}</style><p class=\"x\">"
        self.assertEqual(vd.check_markup(ok), [])
        self.assertTrue(vd.check_markup(ok + '<p class="nope">'))
        self.assertTrue(vd.check_markup(ok + '<p style="color:var(--b)">'))

    def test_private(self):
        self.assertTrue(vd.check_private("x", "我的持股 3 張"))
        self.assertTrue(vd.check_private("x", "someone@example.com"))
        self.assertEqual(vd.check_private("x", "主動式 ETF 持有 16 檔"), [])


class TestChipsMarkup(unittest.TestCase):
    def test_filters_are_buttons(self):
        html = uf.build_chips_html({"SNDK": META}, {"SNDK": {"close": 900}})
        self.assertNotIn('<span class="chip"', html)
        self.assertIn('aria-pressed="true"', html)


if __name__ == "__main__":
    unittest.main()
