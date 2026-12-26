from pathlib import Path
import io
from unittest.mock import patch
from scripts import check_privacy
import sys
import tempfile
import unittest

from scripts.check_privacy import hits

MINE = "我的"
PERSONAL = "個人"
SELF = "本人"
FAMILY = "媽媽的"
HOUSEHOLD = "家庭"
GATE = Path(__file__).resolve().parents[1] / "scripts/check_privacy.py"


class Privacy(unittest.TestCase):
    def test_private(self):
        for phrase in [PERSONAL + "持股", "重分析" + "持股", "持股" + "3檔",
                       MINE + "持有", MINE + "股數", SELF + "張數",
                       "買入" + "成本", "成本" + "價", MINE + "均價",
                       "帳面" + "損益", MINE + "未實現" + "損益", "持" + "倉",
                       MINE + "庫存", MINE + "部位", "加碼" + "了",
                       "已買" + "進", "買進" + "了", "賣出" + "了",
                       PERSONAL + "績效", "portfolio-" + "dashboard",
                       "research_" + "queue", FAMILY + "帳戶",
                       "帳號" + "TEST9999"]:
            self.assertTrue(hits(phrase))

    def test_public(self):
        for phrase in ("法人持股比例 外資持股比率 主動式ETF持股 機構持股變動 增加持股 已持股者 "
                       "流通股數 買進股數 賣出股數 持股張數 庫存 毛利率 營收成本 成本結構 "
                       "非個人持股建議 不構成任何個人持倉或操作建議 市場均價 不計未實現損益").split():
            self.assertFalse(hits(phrase))
        self.assertFalse(hits("auto: 盤後更新現價偏移/資料齡/處置同步/三大法人籌碼 2026/12/21 18:47"))

    def scan(self, *args):
        with patch.object(sys, "argv", [str(GATE), *args]), patch("sys.stdout", new_callable=io.StringIO) as out:
            return check_privacy.main(), out.getvalue()

    def test_messages(self):
        cases = ("更新持股清單 持股重分析第1批 目前持股 持有部位 庫存股數 股數 張數 均價 "
                 "持有 庫存 部位").split() + ["Paul 持股", "持有 5 張", HOUSEHOLD + "帳戶 WF"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "msg"
            for message in cases:
                path.write_text("update\n\n" + message)
                self.assertEqual(self.scan("--commit-msg-file", str(path))[0], 1, message)
            for message in ("新增主動式 ETF 持有度維度", "外資持股比率", "處分持股籌碼壓力",
                            "research: 2330 輕量 更新 2026-12-25",
                            "auto: 新頁面補上 noindex(不給搜尋引擎收錄)",
                            "auto: 盤後更新現價偏移/資料齡/處置同步/三大法人籌碼 2026/12/19 00:30"):
                path.write_text(message)
                self.assertEqual(self.scan("--commit-msg-file", str(path)), (0, ""))

    def test_product(self):
        product = PERSONAL + "績效儀表板"
        self.assertFalse(hits("/03. " + product + "/dashlib/related.py"))
        self.assertTrue(hits(product + " +10%"))
        self.assertTrue(hits("/" + product + "/", message=True))
        self.assertTrue(hits("<b>持有</b> 5 張"))
        self.assertTrue(hits(MINE + "<span>持有部位</span>"))

    @patch.object(check_privacy, "git")
    def test_ranges(self, git):
        git.side_effect = ["abc\n", "更新持股清單"]
        self.assertEqual(self.scan("--commit-range", "base..tip")[0], 1)
        for content, status in [("法人持股比例", 0), (MINE + "持股 9999", 1)]:
            git.side_effect = ["test.html\0", "+++ b/test.html\n@@ -0,0 +1 @@\n+<b>" + content + "</b>"]
            result, output = self.scan("--diff-range", "base..tip")
            self.assertEqual(result, status)
            self.assertNotIn("9999", output)

    @patch.object(check_privacy, "git")
    def test_private_files(self, git):
        for name in ["in/sub-HANDOFF-old.JSON", "research_" + "queue2.json"]:
            for args in [("--all",), ("--diff-range", "base..tip")]:
                git.side_effect = [name + "\0", ""]
                self.assertEqual(self.scan(*args), (1, "index:0:private-input\n"))


if __name__ == "__main__":
    unittest.main()
