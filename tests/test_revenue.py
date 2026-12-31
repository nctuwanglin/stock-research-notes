# -*- coding: utf-8 -*-
"""月營收自動比對:門檻文字解析、狀態判定、沿用舊結果、頁面標示。不連網。"""
import json
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import revenue as rv                    # noqa: E402
import update_freshness as uf           # noqa: E402
import build_note as bn                 # noqa: E402


def ev(text, code="1111", d="2027-01-10"):
    return {"date": d, "code": code, "event": text, "approx": False}


class TestThreshold(unittest.TestCase):
    CASES = {
        "甲 12 月營收:不低於 1,200.5 億元,Q4 營收才會年增": 1200.5,
        "甲 12 月營收:Q4 營收須高於 Q3 的 1,970.59 億元,即 12 月達 505 億元以上": 505,
        "甲 12 月營收:Q4 須達財測下限 2,101 億元,即 12 月約 836 億元以上": 836,
        "甲 12 月營收:公司預期高於 11 月的 26.35 億元,沒有成長就是落空": 26.35,
        "甲 12 月營收:低於 300 億元(11 月為 305.20 億元)代表漲價動能結束": 300,
        "甲 12 月營收:是否維持 450 億元以上(11 月為 465.99 億元)": 450,
        "甲 12 月營收:需約 52 億元以上,Q4 才會達到 150 億元": 52,
        "甲 12 月營收:達到約 3,900 億元,才能持平;低於 3,500 億元代表遞延": 3900,
        # 沒有可比的單月營收門檻
        "甲 12 月營收:Q4 營收是否落在財測區間": None,
        "甲 12 月營收:能否連十個月創高、Q4 是否達 535 億元以上": None,
        "甲 12 月營收(慣例每月 5 日前後):是否如公司預告,低於 11 月的 49.79 億元": None,
        "甲 12 月營收:金控以自結獲利為主,單月低於 10 億元代表 ROE 假設仍偏高": None,
        "甲 Q4 法說:2027 年營收目標是否仍為 160 億元": None,
    }

    def test_texts(self):
        for text, want in self.CASES.items():
            self.assertEqual(rv.threshold(text), want, text)

    def test_event_month(self):
        self.assertEqual(rv.event_month(ev("甲 12 月營收:x")), "2026-12")
        self.assertEqual(rv.event_month(ev("甲 12 月與 Q4 營收(慣例每月 5 日)", d="2027-01-05")), "2026-12")
        self.assertEqual(rv.event_month(ev("1月營收公告", d="2027-02-10")), "2027-01")
        self.assertIsNone(rv.event_month(ev("甲 2027 年 AI 營收目標", d="2027-01-29")))
        self.assertIsNone(rv.event_month(ev("甲 11 月營收回顧", d="2027-01-29")))


class TestJudge(unittest.TestCase):
    def test_states(self):
        t = "甲 12 月營收:不低於 100 億元"
        for rev, want in ((100, "ok"), (124.9, "ok"), (125, "beat"), (99, "near"), (95, "near"), (94.9, "miss")):
            self.assertEqual(rv.judge(t, (round(rev * 1e5), 10**7, 10**7))["state"], want, rev)

    def test_flat_is_not_near(self):
        """門檻寫小數兩位,千元尾數不該讓持平變成略低。"""
        self.assertEqual(rv.judge("甲 12 月營收:是否高於 11 月的 764.52 億元", (76451990, 76451990, 1))["state"], "ok")

    def test_implausible_threshold_goes_manual(self):
        self.assertEqual(rv.judge("甲 12 月營收:不低於 900 億元", (10**7, 10**7, 0))["state"], "manual")


class TestUpdate(unittest.TestCase):
    EV = [ev("甲 12 月營收:不低於 100 億元"), ev("乙 12 月營收:不低於 100 億元", "2222")]

    def run_update(self, old, day, rows):
        calls = []

        def fetch(month, want):
            calls.append((month, want))
            return rows
        return rv.update(self.EV, old, date.fromisoformat(day), fetch), calls

    def test_keep_old_and_fetch_missing(self):
        r, calls = self.run_update({}, "2026-12-31", {})
        self.assertEqual((r["stocks"], calls), ({}, []))                       # 12 月還沒結束,不抓
        r, _ = self.run_update({}, "2027-01-06", {"1111": (10**7, 10**7, 10**7)})
        self.assertEqual(list(r["stocks"]), ["1111"])
        r2, calls = self.run_update(r, "2027-01-08", {"2222": (9 * 10**6, 10**7, 10**7)})
        self.assertEqual(calls, [("2026-12", ["2222"])])
        self.assertEqual(r2["stocks"]["1111"]["seen"], "2027-01-06")           # 首次看到的日期不變
        self.assertEqual(r2["stocks"]["2222"]["state"], "miss")
        r3, calls = self.run_update(r2, "2027-02-20", {})                      # 之後的月份仍保留
        self.assertEqual((r3["stocks"], calls), (r2["stocks"], []))

    def test_no_data_is_reported(self):
        self.assertEqual(self.run_update({}, "2027-01-06", {})[0]["no_data"], ["2026-12"])


class TestParse(unittest.TestCase):
    def test_mops_row(self):
        row = "".join(f"<td>{x}</td>" for x in ("2330", "台積電", "561,906,541", "586,890,319", "343,613,802",
                                                "-4.25", "63.52", "1", "1", "1", "-"))
        self.assertEqual(rv.parse_mops(f"<table><tr>{row}<tr><th>合計</th></table>"),
                         {"2330": (561906541, 586890319, 343613802)})


class TestDisplay(unittest.TestCase):
    STOCKS = {c: {"name": c, "file": f"{c}.html", "market": "twse"} for c in ("1111", "2222", "3333")}

    def test_calendar_marks_published(self):
        evs = [ev("甲 12 月營收:不低於 100 億元", c) for c in self.STOCKS]
        rows = {"1111": (10**7, 10**7, 10**7), "2222": (9 * 10**6, 10**7, 10**7)}
        rev = rv.update(evs, {}, date(2027, 1, 11), lambda m, w: rows)["stocks"]
        h = uf.build_calendar_html(evs, self.STOCKS, {}, date(2027, 1, 11), rev)
        self.assertIn("已公布 2 檔", h)
        self.assertIn("明顯低於門檻", h)
        later = evs + [ev("甲 Q4 財報", d="2027-03-10")]                         # 過期未驗證的筆數不含已公布的
        self.assertIn("另有 1 筆", uf.build_calendar_html(later, self.STOCKS, {}, date(2027, 1, 30), rev))
        solo = uf.build_calendar_html(evs[:1], self.STOCKS, {}, date(2027, 1, 11), rev)
        self.assertNotIn("待驗證", solo)
        self.assertIn("待驗證", uf.build_calendar_html(evs[:1], self.STOCKS, {}, date(2027, 1, 11), {}))

    def test_line_is_plain(self):
        r = {"month": "2026-12", **rv.judge("甲 12 月營收:不低於 100 億元", (9 * 10**6, 10**7, 0))}
        self.assertEqual(rv.line(r), "12 月營收 90 億元(月 -10.0%),明顯低於門檻 100 億元(-10.0%)。程式自動比對,內文尚未改寫")

    def test_price_card(self):
        self.assertEqual([bn.price_text(v, False) for v in (1875.0, 101.5, 24.05, 120)], ["1,875", "101.5", "24.05", "120"])
        self.assertEqual(bn.price_text(285.5, True), "$285.50")
        for f in (Path(bn.NOTES)).glob("*.json"):
            n = json.loads(f.read_text(encoding="utf-8"))
            self.assertEqual(n["cards"][0][0], "現價", f.name)


if __name__ == "__main__":
    unittest.main()
