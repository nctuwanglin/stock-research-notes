# 私人研究筆記

個股估值儀表板,GitHub Pages 靜態網站。這是**公開**網站:不得寫入任何人的持股股數、成本、帳戶或個人資料。

## 資料怎麼流動

| 檔案 | 內容 | 誰寫 |
|---|---|---|
| `data/notes/<代號>.json` | 一次分析的全部內容(EPS、倍數、失效價、事件、來源) | 人工/Claude 分析時 |
| `<代號>-<英文名>.html`、`index.html` 卡片、`data/stocks.json`、`data/calendar.json` | 由上面推導 | `scripts/build_note.py` |
| `data/revenue.json` | 月營收和各檔驗證點門檻的自動比對結果,顯示在個股頁結論卡與日曆 | `revenue.py`(GitHub Actions) |
| `data/prices.json`、`data/chips.json`,以及頁面的現價列、處置標籤、籌碼區塊 | 每日盤後資料 | `update_freshness.py`、`update_chips.py`(GitHub Actions) |

`data/notes/` 只有 2026/12/24 之後重新分析過的個股;其他頁面仍是舊的手寫 HTML,重新分析時改用新流程。

## 重新分析一檔

1. 查最新股價、財報、月營收與新聞,寫好 `data/notes/<代號>.json`(照現有檔案的欄位)。只填原始數字,目標價、上檔、報酬風險比、情境價位都由程式算;`cards` 的「現價」也由 `price` 產生。
   月營收驗證點寫成「N 月營收:不低於 X 億元,…」(單月、億元),程式才能自動比對;沒有單一門檻就照實描述。
2. `python3 scripts/build_note.py 2330 NVDA`:產生頁面並把卡片移到最上方(依參數順序)。`--copy <資料夾>` 可另存副本。
3. `python3 scripts/update_freshness.py && python3 scripts/update_chips.py`
4. 檢查(CI 也會跑同一組):
   ```bash
   python3 -m unittest discover -s tests -q
   python3 scripts/validate_dashboards.py --strict
   python3 scripts/build_note.py --check
   python3 scripts/ensure_noindex.py --check
   ```
   commit 之後、push 之前再跑一次隱私檢查(提交訊息也是公開的;CI 要推上去後才會檢查):
   ```bash
   python3 scripts/check_privacy.py --commit-range origin/main..HEAD --diff-range origin/main..HEAD
   ```
5. 用瀏覽器看桌機與手機版,再 commit、push,確認線上版本已更新。

## 評等規則(寫在程式裡,不符合就無法產生頁面)

- 目標價 = 一種高信度方法的 EPS(或每股淨值)× 倍數。**不把不同方法的結果平均**,其他方法只列對照。
- 偏多:上檔 ≥ 10% 且報酬風險比 ≥ 1.5。中性:上檔 −10%~+15%。觀望:上檔 ≤ −10%。
- 失效價必須低於現價,並寫明對應哪個投資邏輯失效。
- 查不到就寫「查無」,本站自己的假設要標明「本站假設」。

## 顯示慣例

- 綠漲紅跌。
- 「資料」日期是分析基準日,「製表」是產生日,「最新收盤」每天更新;三者不可混用。
- 抓不到價格要顯示抓取失敗,不可以留白。
- 分析日之後有股票分割,每日腳本會換算目標價與失效價;價差過大又查不到分割時,顯示「價位基準待確認」,不顯示漲跌幅。

## 其他程式會解析這個網站,改格式前先確認

- 主動式 ETF 儀表板:用 `href="((\d{4})-[a-z0-9-]+\.html)"` 從首頁取出代號與檔名。
- 另有本機工具解析首頁卡片的 `class="tk"`、`badge`(估值、結論)、`oneliner`、`製表 YYYY/MM/DD`,以及 `data/stocks.json`。
