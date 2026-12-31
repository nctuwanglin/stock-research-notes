#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
研究筆記每日更新腳本(盤後執行):
1. 抓 TWSE/TPEx 收盤價 → 更新 index.html 每張卡片的「現價偏移 % + 資料齡」(.fresh div)
2. 讀處置股儀表板(本機 ~/twse-disposition 優先,失敗改線上) → 同步卡片處置/注意徽章(.autodispo span)
3. 由 data/calendar.json + 處置迄日 產生催化劑日曆(CALENDAR_START/END 標記區)
4. 用 twse-disposition 的 stock_info.json tags 補充卡片 data-tags
5. 寫 data/prices.json 供其他儀表板取用
只改 index.html 的標記區與佔位元素,不動任何分析本文。
"""
import csv
import io
import json
import os
import re
import ssl
import subprocess
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = os.path.join(BASE, "index.html")
STOCKS_JSON = os.path.join(BASE, "data", "stocks.json")
CAL_JSON = os.path.join(BASE, "data", "calendar.json")
PRICES_JSON = os.path.join(BASE, "data", "prices.json")
REVENUE_JSON = os.path.join(BASE, "data", "revenue.json")   # scripts/revenue.py 產生的月營收比對結果

TWSE_STOCK_DAY = "https://www.twse.com.tw/exchangeReport/STOCK_DAY_ALL?response=json"
TPEX_QUOTES = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
DISPO_LOCAL = os.path.expanduser("~/twse-disposition/index.html")
DISPO_URL = "https://nctuwanglin.github.io/twse-disposition/"
STOCKINFO_LOCAL = os.path.expanduser("~/twse-disposition/data/stock_info.json")
STOCKINFO_URL = "https://nctuwanglin.github.io/twse-disposition/data/stock_info.json"

US_EASTERN = ZoneInfo("America/New_York")
TAIPEI = ZoneInfo("Asia/Taipei")   # GitHub Actions 跑在 UTC,日期一律以台灣為準
# range 取 6 個月:除了最後收盤,也要涵蓋分析日之後的股票分割(events=split)
YAHOO_CHART = "https://{host}.finance.yahoo.com/v8/finance/chart/{code}?range=6mo&interval=1d&events=split"
NASDAQ_INFO = "https://api.nasdaq.com/api/quote/{code}/info?assetclass=stocks"
NASDAQ_TS = re.compile(r"([A-Z][a-z]{2})\s+(\d{1,2}),\s*(\d{4})")
MONTHS = {m: i + 1 for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
     "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])}

TAG_ZH = {"memory": "記憶體", "packaging": "封測", "icmanufacturing": "晶圓代工",
          "icdesign": "IC設計", "power": "電源", "pcb": "PCB", "passive": "被動元件",
          "optical": "光學", "satellite": "衛星", "shipping": "航運",
          "finance": "金融", "telecom": "電信"}


def _fetch_via_curl(url, timeout):
    """回退路徑,僅在 urllib 的 SSL 驗證失敗時使用。curl 走 macOS 系統信任庫,
    仍會驗證憑證鏈(不是關閉驗證),只是能接受 Python/OpenSSL 較嚴格判定為
    「缺 Subject Key Identifier」而拒絕、但瀏覽器與 curl 均接受的憑證。"""
    r = subprocess.run(
        ["curl", "-sS", "-A", "Mozilla/5.0 (research-notes-updater)",
         "--max-time", str(timeout), url],
        capture_output=True, timeout=timeout + 5)
    if r.returncode != 0:
        raise RuntimeError(f"curl exit {r.returncode}: {r.stderr.decode(errors='replace')[:200]}")
    return r.stdout.decode("utf-8", errors="replace")


def fetch(url, timeout=30, retries=3):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (research-notes-updater)",
                "Accept": "text/csv,application/json,*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", errors="replace")
        except urllib.error.URLError as e:
            last = e
            if isinstance(e.reason, ssl.SSLCertVerificationError):
                # 已知個案:某些 TWSE CDN 端點的憑證鏈缺 Subject Key Identifier,
                # OpenSSL 嚴格拒絕但系統信任庫(curl 走的路徑)接受,直接改走 curl
                # 而非放寬 Python 的驗證設定,以免真的中間人攻擊也被靜默放行。
                try:
                    return _fetch_via_curl(url, timeout)
                except Exception as ce:
                    last = ce
            import time
            time.sleep(2 * (i + 1))
        except Exception as e:
            last = e
            import time
            time.sleep(2 * (i + 1))
    raise last


def us_today():
    """當前美東日期。日期規則的基準:只收嚴格早於此日期的資料點。"""
    return datetime.now(US_EASTERN).date()


def parse_yahoo_chart(text, ref_date, code):
    """Yahoo chart JSON → (yyyymmdd, close);無可用資料回 None。

    只接受日期嚴格早於 ref_date(當前美東日)的日 K,避開未完成的盤中棒——
    GitHub 排程延遲 5~8 小時時,執行時點可能落在美股盤中。
    timestamp 是場次「開盤」時刻(09:30 ET),需先加 gmtoffset 才能還原美東日期。
    刻意不用 meta.regularMarketPrice:該欄位盤中會回傳盤中價。
    """
    try:
        r = json.loads(text)["chart"]["result"][0]
        ts = r["timestamp"]
        closes = r["indicators"]["quote"][0]["close"]
        off = r["meta"]["gmtoffset"]
        symbol = r["meta"]["symbol"] or ""
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    if symbol.upper() != code.upper():
        return None
    if not isinstance(ts, list) or not isinstance(closes, list) or len(ts) != len(closes):
        return None
    for t, c in zip(reversed(ts), reversed(closes)):
        if c is None:
            continue
        d = datetime.fromtimestamp(t + off, tz=timezone.utc).date()
        if d < ref_date:
            return d.strftime("%Y%m%d"), float(c)
    return None


def parse_yahoo_splits(text, code):
    """Yahoo chart JSON → [(yyyy-mm-dd, 倍數)];1 拆 8 回傳 8.0。沒有分割或格式不符回空清單。"""
    try:
        r = json.loads(text)["chart"]["result"][0]
        if (r["meta"]["symbol"] or "").upper() != code.upper():
            return []
        off = r["meta"]["gmtoffset"]
        out = []
        for e in ((r.get("events") or {}).get("splits") or {}).values():
            d = datetime.fromtimestamp(e["date"] + off, tz=timezone.utc).date()
            out.append((d.isoformat(), e["numerator"] / e["denominator"]))
        return sorted(out)
    except (ValueError, KeyError, IndexError, TypeError, ZeroDivisionError):
        return []


def split_factor(splits, analysis_date):
    """分析日之後生效的分割,累乘成一個倍數;沒有就是 1。"""
    f = 1.0
    for d, k in splits or []:
        if d > analysis_date and k > 0:
            f *= k
    return f


def apply_split(meta, factor):
    """把分析當時的價位換算成分割後價位。只用於顯示,不改 stocks.json。"""
    if not factor or factor == 1:
        return meta
    out = dict(meta, split_factor=factor)
    for k in ("analysis_price", "target", "stop"):
        if meta.get(k) is not None:
            out[k] = round(meta[k] / factor, 2)
    return out


# 收盤價與分析基準價差到這個程度,通常是分割、減資或代號錯置,不是行情
SCALE_LO, SCALE_HI = 0.35, 3.0


def scale_suspect(meta, close):
    base = meta.get("analysis_price")
    return bool(base and close and not SCALE_LO <= close / base <= SCALE_HI)


def last_us_weekday(ref):
    """ref 之前最近的平日(不含美股假日;遇假日只會多試一個來源,不影響結果)。"""
    d = ref - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def parse_nasdaq_info(text, ref_date, code):
    """Nasdaq quote info JSON → (yyyymmdd, close);無可用資料回 None。

    此端點失敗時回 HTTP 200 但 data 為 null(錯誤碼在 status.bCodeMessage),
    所以必須檢查 data 非 null,不能只看 HTTP 狀態碼。
    """
    try:
        d = json.loads(text).get("data")
        symbol = (d or {}).get("symbol") or ""
        pdata = (d or {}).get("primaryData") or {}
        raw = (pdata.get("lastSalePrice") or "").replace("$", "").replace(",", "").strip()
        stamp = pdata.get("lastTradeTimestamp") or ""
        close = float(raw)
    except (ValueError, AttributeError, TypeError):
        return None
    if symbol.upper() != code.upper():
        return None
    m = NASDAQ_TS.search(stamp)
    if not m or m.group(1) not in MONTHS:
        return None
    try:
        dt = date(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2)))
    except ValueError:
        return None
    if dt >= ref_date:
        return None
    return dt.strftime("%Y%m%d"), close


def fetch_us_closes(codes, splits=None):
    """美股收盤價 {code: (yyyymmdd, close)}。個股三段備援全失敗即不出現在結果中。

    來源偶爾會把最近一個交易日的收盤留空(2026/12/23 實際發生,整批停在 12/21),
    此時不直接接受較舊的一筆,而是續試下一個來源,最後取日期最新者。
    傳入 splits(dict)時順便填入 {code: [(日期, 倍數)]}。

    順序:Yahoo query1 → Yahoo query2 → Nasdaq。
    query1/query2 是不同主機,分別重試對 429 速率限制有實質幫助;
    Nasdaq 排第三是因為覆蓋率有缺口(實測 SNDK 持續回 code 3004)。
    """
    ref = us_today()
    want = last_us_weekday(ref).strftime("%Y%m%d")
    out = {}
    for code in codes:
        best = None
        for url, parser in (
            (YAHOO_CHART.format(host="query1", code=code), parse_yahoo_chart),
            (YAHOO_CHART.format(host="query2", code=code), parse_yahoo_chart),
            (NASDAQ_INFO.format(code=code), parse_nasdaq_info),
        ):
            host = url.split("/")[2]
            try:
                text = fetch(url, retries=2)
                got = parser(text, ref, code)
                if splits is not None and parser is parse_yahoo_chart and code not in splits:
                    splits[code] = parse_yahoo_splits(text, code)
            except Exception as e:
                print(f"WARN us {code} via {host}: {e}", file=sys.stderr)
                continue
            if got:
                if best is None or got[0] > best[0]:
                    best = got
                if best[0] >= want:
                    break
                continue
            print(f"WARN us {code} via {host}: no usable bar", file=sys.stderr)
        if best:
            out[code] = best
            if best[0] < want:
                print(f"NOTE us {code}: 最新收盤為 {best[0]}(預期 {want},可能是美股休市)", file=sys.stderr)
        else:
            print(f"WARN us {code}: all sources failed", file=sys.stderr)
    return out


def us_errors(us_codes, us):
    """已登記美股 vs 實際抓到的美股 → errors token 清單。

    全滅(已登記至少一檔,但一檔都沒抓到)回傳 us_all_failed;部分缺漏回傳
    us_missing:CODE1,CODE2。兩者字串不同純粹是為了讓 log 一眼區分「整批來源
    掛掉」與「單一個股缺漏」,workflow 本身只判斷這份清單是否非空,不比對字串內容。
    """
    missing = [c for c in us_codes if c not in us]
    if missing and not us:
        return ["us_all_failed"]
    if missing:
        return [f"us_missing:{','.join(missing)}"]
    return []


def fetch_twse_closes():
    """TWSE STOCK_DAY_ALL:response=json 實際回 CSV(欄位 0=民國日期 1=代號 8=收盤價)。"""
    try:
        text = fetch(TWSE_STOCK_DAY)
    except Exception as e:
        print(f"WARN twse fetch failed: {e}", file=sys.stderr)
        return "", {}
    resp_date, quotes = "", {}
    for r in csv.reader(io.StringIO(text)):
        if len(r) < 11 or not (r[0].isdigit() and len(r[0]) == 7):
            continue
        if not resp_date:
            resp_date = str(int(r[0][:3]) + 1911) + r[0][3:]
        code = r[1].strip()
        raw = r[8].strip()
        if code and raw not in ("", "--", "---"):
            try:
                quotes[code] = float(raw.replace(",", ""))
            except ValueError:
                pass
    return resp_date, quotes


def fetch_tpex_closes():
    """TPEx openapi 上櫃全股收盤(JSON array)。欄位名歷有變動,防禦性取值。"""
    try:
        data = json.loads(fetch(TPEX_QUOTES))
    except Exception as e:
        print(f"WARN tpex fetch failed: {e}", file=sys.stderr)
        return "", {}
    resp_date, quotes = "", {}
    for row in data if isinstance(data, list) else []:
        code = (row.get("SecuritiesCompanyCode") or row.get("Code") or "").strip()
        raw = (row.get("Close") or row.get("ClosingPrice") or "").strip()
        d = (row.get("Date") or row.get("DataDate") or "").strip()
        if d and not resp_date:
            resp_date = d.replace("/", "").replace("-", "")
            if len(resp_date) == 7:  # 民國
                resp_date = str(int(resp_date[:3]) + 1911) + resp_date[3:]
        if code and raw not in ("", "--", "---"):
            try:
                quotes[code] = float(raw.replace(",", ""))
            except ValueError:
                pass
    return resp_date, quotes


def load_dispo():
    """
    回傳 (處置 {code:{auction,end}}, 注意 set(codes), 名單資料日期 str)。
    本機優先,線上備援,都失敗回空。資料日期供個股頁 sub 行標註對照基準,
    沒抓到就回空字串讓下游寫「日期查無」,不要猜。
    """
    html = ""
    if os.path.exists(DISPO_LOCAL):
        html = open(DISPO_LOCAL, encoding="utf-8").read()
    else:
        try:
            html = fetch(DISPO_URL)
        except Exception as e:
            print(f"WARN dispo fetch failed: {e}", file=sys.stderr)
            return {}, set(), ""
    dispo = {}
    pat = re.compile(
        r'class="ticker[^"]*"[^>]*>(\d{4,6})</span>.*?class="pill[^"]*">([^<]*撮合)</span>'
        r'(?:.*?~\s*([0-9/]+))?', re.S)
    for m in pat.finditer(html):
        code, auction, end = m.group(1), m.group(2), (m.group(3) or "")
        if code not in dispo:
            dispo[code] = {"auction": auction, "end": end}
    attn = set()
    m = re.search(r'注意累計[^：:]*[：:]\s*<span[^>]*>([^<]+)</span>', html)
    if m:
        attn = set(re.findall(r'(\d{4,6})', m.group(1)))
    md = re.search(r'(\d{4})[./](\d{1,2})[./](\d{1,2})(?:(?!\d{4}[./]).){0,150}?自動更新', html, re.S)
    dispo_date = f"{md.group(1)}/{int(md.group(2)):02d}/{int(md.group(3)):02d}" if md else ""
    if not dispo_date:
        # 處置股儀表板改版後首頁不再印「自動更新」日期,改讀同目錄 dispo.json 的 date
        try:
            jpath = os.path.join(os.path.dirname(DISPO_LOCAL), "dispo.json")
            if os.path.exists(jpath):
                jd = json.load(open(jpath, encoding="utf-8")).get("date", "")
            else:
                jd = json.loads(fetch(DISPO_URL.rsplit("/", 1)[0] + "/dispo.json")).get("date", "")
            mj = re.match(r"(\d{4})-(\d{2})-(\d{2})", jd or "")
            if mj:
                dispo_date = "/".join(mj.groups())
        except Exception as e:
            print(f"WARN dispo.json date fallback failed: {e}", file=sys.stderr)
    return dispo, attn, dispo_date


def build_dispo_note(code, dispo, attn, dispo_date):
    """
    個股頁 sub 行的處置狀態句(純文字,無標籤)。
    先前各儀表板把這句寫死、日期各不相同且會過期,改由本函式每日重寫。
    """
    ref = f"(對照處置股儀表板 {dispo_date} 資料)" if dispo_date else "(處置股名單日期查無)"
    if code in dispo:
        d = dispo[code]
        end = f",至 {d['end']}" if d["end"] else ""
        return f"處置中:{d['auction']}{end}{ref}"
    if code in attn:
        return f"注意股累計中{ref}"
    return f"未列入處置股/注意股名單{ref}"


def fill_dashboard_dispo(stocks, dispo, attn, dispo_date):
    """
    把處置徽章與狀態句同步到各個股頁。
    h1 的 autodispo 以 `</span></h1>` 為右界、sub 的 dispostat 內容限純文字,
    兩者都能重複執行而不累加(與 index.html 的 autodispo 同一套作法)。
    """
    filled, missing = 0, []
    for code, meta in stocks.items():
        if meta.get("market") == "us":     # 美股無處置/注意股制度
            continue
        path = os.path.join(BASE, meta["file"])
        if not os.path.exists(path):
            missing.append(meta["file"])
            continue
        s = open(path, encoding="utf-8").read()
        orig = s
        badge = build_dispo_badge(code, dispo, attn, meta["market"])
        s, n1 = re.subn(
            rf'(<span class="autodispo" data-code="{re.escape(code)}">).*?(</span></h1>)',
            lambda m: m.group(1) + badge + m.group(2), s, count=1, flags=re.S)
        note = build_dispo_note(code, dispo, attn, dispo_date)
        s, n2 = re.subn(
            rf'(<span class="dispostat" data-code="{re.escape(code)}">)[^<]*(</span>)',
            lambda m: m.group(1) + note + m.group(2), s, count=1)
        if not (n1 and n2):
            missing.append(f"{meta['file']}(缺佔位符 h1={n1} sub={n2})")
            continue
        if s != orig:
            open(path, "w", encoding="utf-8").write(s)
        filled += 1
    return filled, missing


def load_tags_supplement():
    """讀 twse-disposition 的 stock_info.json,回傳 {code: [中文tags]}。失敗回空。"""
    raw = None
    if os.path.exists(STOCKINFO_LOCAL):
        raw = open(STOCKINFO_LOCAL, encoding="utf-8").read()
    else:
        try:
            raw = fetch(STOCKINFO_URL)
        except Exception:
            return {}
    try:
        info = json.loads(raw)
    except Exception:
        return {}
    out = {}
    for code, v in info.items():
        if code.startswith("_") or not isinstance(v, dict):
            continue
        tags = [TAG_ZH[t] for t in (v.get("tags") or "").split() if t in TAG_ZH]
        if tags:
            out[code] = tags
    return out


def age_days(analysis_date, today):
    try:
        d = datetime.strptime(analysis_date, "%Y-%m-%d").date()
        return (today - d).days
    except ValueError:
        return None


def build_fresh_html(meta, close, price_date, today):
    parts = []
    if close is not None:
        base = meta["analysis_price"]
        pct = round((close / base - 1) * 100, 1) + 0.0 if base else 0.0   # +0.0 避免顯示「−0.0%」
        cls = "up" if pct > 0.05 else ("down" if pct < -0.05 else "flat")
        arrow = "▲" if pct > 0.05 else ("▼" if pct < -0.05 else "―")
        dstr = f"{price_date[4:6]}/{price_date[6:8]}" if len(price_date) == 8 else price_date
        prefix = "$" if meta.get("market") == "us" else ""
        parts.append(f'最新收盤 <b>{prefix}{close:g}</b>({dstr})'
                     f'<span class="{cls}"> {arrow} 較分析價 {pct:+.1f}%</span>')
    else:
        parts.append("最新收盤:查無(來源未回傳)")
    n = age_days(meta["analysis_date"], today)
    if n is not None:
        acls = "age-ok" if n <= 7 else ("age-warn" if n <= 30 else "age-old")
        label = "" if n <= 7 else ("・建議留意時效" if n <= 30 else "・分析已陳舊,建議重跑")
        parts.append(f'<span class="{acls}">資料齡 {n} 天{label}</span>')
    return "|".join(parts)


RATING_LABEL = {"buy": ("偏多", "green"), "hold": ("中性", "amber"), "avoid": ("觀望", "red")}


# 評等門檻(與 validate_dashboards.py R5、stock-analyzer skill 同一套):
# 偏多需上檔 >= +10%;中性帶 -10% ~ +15%(上緣含質化放寬);觀望需 <= -10%。
RATING_BAND = {"buy": (10.0, None), "hold": (-10.0, 15.0), "avoid": (None, -10.0)}
RATING_BAND_TXT = {"buy": "≥+10%", "hold": "-10%~+15%", "avoid": "≤-10%"}


def review_state(meta, close):
    """評等是否「待重評」:回傳 (state, 以最新收盤計的上檔%)。

    state: "stop"  = 收盤已跌破頁面自己的失效價(左側計畫依定義不適用)
           "drift" = 股價漂移後,以最新收盤重算的上檔空間已落在評等門檻之外
           ""      = 評等與現價仍相符(或缺資料無法判斷)
    評等本身不自動翻面(那是研究結論,只有重跑才改);這裡只負責把「已過期」標出來,
    讓首頁可篩選、徽章可降色,不必等人工逐檔比對。
    """
    tgt, stop, rating = meta.get("target"), meta.get("stop"), meta.get("rating")
    if close is None or tgt is None:
        return "", None
    if scale_suspect(meta, close):
        return "drift", None
    up = (tgt / close - 1) * 100
    if stop is not None and close <= stop:
        return "stop", up
    lo, hi = RATING_BAND.get(rating, (None, None))
    if (lo is not None and up < lo) or (hi is not None and up > hi):
        return "drift", up
    return "", up


def build_verdict_html(meta, close):
    """
    結論卡的動態列:用「最新收盤」而非分析價重算距目標價空間,避免數字隨股價漂移而過期。
    評等徽章沿用 stocks.json 的 rating(分析當下的判斷),不隨股價自動翻面——
    評等是研究結論,只有重跑分析才該改;會變的只有「還剩多少空間」。
    """
    tgt = meta.get("target")
    if tgt is None:
        return "目標價未登記"
    prefix = "$" if meta.get("market") == "us" else ""
    ref = close if close is not None else meta["analysis_price"]
    tag = "現價" if close is not None else "分析價"
    if scale_suspect(meta, close):
        # 不顯示上檔 %:基準不同的價格相除只會得到誤導的數字(SNDK 1 拆 8 曾顯示 +989%)
        return (f'{tag} <b>{prefix}{ref:g}</b>'
                f'<span class="stopalert">⚠ 價位基準待確認:分析當時為 {prefix}{meta["analysis_price"]:g},'
                f'差距過大,可能有股票分割或減資,目標價與失效價暫不比較</span>')
    up = (tgt / ref - 1) * 100
    cls = "up" if up > 0 else ("down" if up < 0 else "flat")
    html = (f'{tag} <b>{prefix}{ref:g}</b> → 目標價 <b>{prefix}{tgt:g}</b>'
            f'<span class="{cls}"> ({up:+.1f}%)</span>')
    if meta.get("split_factor"):
        html += f'<span class="flat">|價位已依 1 拆 {meta["split_factor"]:g} 換算</span>'
    # 停損已觸發:收盤跌破自己的失效價時,左側分批計畫依定義已不適用。
    # 這是會隨股價變動的即時狀態,所以由腳本每日重算,不寫死在 HTML 裡。
    stop = meta.get("stop")
    if stop is not None and close is not None and close <= stop:
        # 用 span 而非 div:fill_dashboard_verdict 的取代式是 `(<div class="verdict"...>).*?(</div>)`,
        # 非貪婪會停在第一個 </div>。內容裡若含 </div> 會讓原本的收尾標籤變成孤兒,每跑一次多一個。
        html += (f'<span class="stopalert">⚠ 停損已觸發:收盤 {prefix}{close:g} 已跌破失效價 '
                 f'{prefix}{stop:g},左側分批計畫暫停適用,待重新分析後更新</span>')
    elif review_state(meta, close)[0] == "drift":
        # 沿用 .stopalert 的版型(個股頁已有該樣式),以行內色改為琥珀,不必改 88 份個股頁的 CSS。
        lab = RATING_LABEL.get(meta.get("rating"), ("", ""))[0]
        html += (f'<span class="stopalert" style="color:var(--amber);border-color:var(--amber);'
                 f'background:rgba(245,176,65,.12)">⚠ 評等待重評:以最新收盤計上檔 {up:+.1f}%,'
                 f'已超出「{lab}」門檻({RATING_BAND_TXT.get(meta.get("rating"), "")});'
                 f'評等為 {meta.get("analysis_date", "")} 分析時的判斷</span>')
    return html


def load_revenue():
    """月營收自動比對結果 {代號: {...}};沒有檔案回空 dict。"""
    try:
        with open(REVENUE_JSON, encoding="utf-8") as f:
            return json.load(f).get("stocks") or {}
    except (OSError, ValueError):
        return {}


def revenue_for(revenue, code, d, ev):
    """這筆日曆事件若已由程式比對過營收,回傳結果,否則 None。"""
    r = (revenue or {}).get(code)
    return r if r and r.get("event") == ev and r.get("event_date") == d.isoformat() else None


def fill_dashboard_verdict(stocks, prices, today=None, revenue=None):
    """把結論卡的動態列同步到各個股頁(與 index.html 用同一個 .verdict 佔位符)。

    個股頁另外附上「分析距今幾天」:現價每天更新、分析內容不會,兩者並列時容易誤以為全頁都是新的。
    """
    filled, missing = 0, []
    for code, meta in stocks.items():
        path = os.path.join(BASE, meta["file"])
        if not os.path.exists(path):
            continue
        s = open(path, encoding="utf-8").read()
        orig = s
        html = build_verdict_html(meta, (prices.get(code) or {}).get("close"))
        n_days = age_days(meta["analysis_date"], today) if today else None
        if n_days is not None and n_days > 7:
            html += (f'<span class="flat" style="display:block;font-size:12.5px;margin-top:6px">分析內容停在 {meta["analysis_date"].replace("-", "/")}'
                     f'({n_days} 天前),僅現價每日更新</span>')
        r = (revenue or {}).get(code)
        if r and r.get("seen", "") > meta["analysis_date"]:     # 分析之後才公布的才標,之前的內文已經寫了
            import revenue as rv
            html += ('<span class="flat" style="display:block;font-size:12.5px;margin-top:6px">'
                     f'{rv.line(r)}</span>')
        s, n = re.subn(rf'(<div class="verdict" data-code="{re.escape(code)}">).*?(</div>)',
                       lambda m: m.group(1) + html + m.group(2), s, count=1, flags=re.S)
        if not n:
            missing.append(meta["file"])
            continue
        if s != orig:
            open(path, "w", encoding="utf-8").write(s)
        filled += 1
    return filled, missing


def build_dispo_badge(code, dispo, attn, market):
    # 美股無處置/注意股制度,徽章恆空。保留空標籤讓 SKILL.md 只需一套卡片規則,
    # 且日後若要加美股專屬徽章有現成掛點。
    if market == "us":
        return ""
    if code in dispo:
        d = dispo[code]
        end = f"·至 {d['end']}" if d["end"] else ""
        return f'<span class="badge dispo">處置中·{d["auction"]}{end}</span>'
    if code in attn:
        return '<span class="badge attn">注意股累計中</span>'
    return ""


GROUP_LABEL = {"market": "依市場篩選", "concl": "依結論篩選", "tag": "依產業別篩選",
               "review": "依評等狀態篩選", "sort": "排序方式"}


def build_chips_html(stocks, prices=None):
    """依 stocks.json 自動產生篩選 chips(市場→結論→產業別)。

    產業別過去寫死在 index.html,每次新增產業都要手動同步,實務上必然漏掉;
    改為由資料推導,新標籤登記後隔天自動出現在篩選器。
    """
    tag_n, concl_n, mkt_n = {}, {}, {}
    for v in stocks.values():
        if not isinstance(v, dict):
            continue
        for t in v.get("tags", []):
            tag_n[t] = tag_n.get(t, 0) + 1
        r = v.get("rating")
        if r:
            concl_n[r] = concl_n.get(r, 0) + 1
        m = "us" if v.get("market") == "us" else "tw"
        mkt_n[m] = mkt_n.get(m, 0) + 1
    total = sum(1 for v in stocks.values() if isinstance(v, dict))

    def chip(f, label, n, on=False):
        cnt = f'<span class="n">{n}</span>' if n is not None else ""
        return (f'<button type="button" class="chip{" on" if on else ""}" data-f="{f}" '
                f'aria-pressed="{"true" if on else "false"}">{label}{cnt}</button>')

    rows = []
    # 市場(最上)
    cs = [chip("all", "全部", total, True)]
    for key, lab in (("tw", "台股"), ("us", "美股")):
        if mkt_n.get(key):
            cs.append(chip(f"market:{key}", lab, mkt_n[key]))
    rows.append(f'<div class="chips" id="chips-market" data-dim="market" role="group" aria-label="' + GROUP_LABEL["market"] + '">'
                f'<span class="clabel">市場</span>{"".join(cs)}</div>')
    # 結論
    cs = [chip("all", "全部", total, True)]
    for key, lab in (("buy", "偏多"), ("hold", "中性"), ("avoid", "觀望")):
        if concl_n.get(key):
            cs.append(chip(f"concl:{key}", lab, concl_n[key]))
    rows.append(f'<div class="chips" id="chips-concl" data-dim="concl" role="group" aria-label="' + GROUP_LABEL["concl"] + '">'
                f'<span class="clabel">結論</span>{"".join(cs)}</div>')
    # 產業別(最下,依檔數多寡排序);超過 VISIBLE 個先收起,避免灌爆版面
    VISIBLE = 9
    ordered = sorted(tag_n.items(), key=lambda x: (-x[1], x[0]))
    cs = [chip("all", "全部", total, True)]
    for idx, (t, n) in enumerate(ordered):
        c = chip(f"tag:{t}", t, n)
        if idx >= VISIBLE:
            c = c.replace('class="chip"', 'class="chip more"')
        cs.append(c)
    hidden_n = max(0, len(ordered) - VISIBLE)
    toggle = (f'<button type="button" class="chipmore" data-more="chips-tag" aria-expanded="false" '
              f'data-n="{hidden_n}">＋{hidden_n} 更多</button>' if hidden_n else "")
    rows.append(f'<div class="chips" id="chips-tag" data-dim="tag" role="group" aria-label="' + GROUP_LABEL["tag"] + '">'
                f'<span class="clabel">產業別</span>{"".join(cs)}{toggle}</div>')
    # 狀態:評等是否仍與最新收盤相符(見 review_state);卡片的 data-review 由 main() 每日重寫
    n_stop = n_drift = 0
    for code, v in stocks.items():
        if not isinstance(v, dict):
            continue
        st = review_state(v, ((prices or {}).get(code) or {}).get("close"))[0]
        n_stop += st == "stop"
        n_drift += st == "drift"
    cs = [chip("all", "全部", total, True),
          chip("review:need", "評等待重評", n_stop + n_drift),
          chip("review:stop", "停損已觸發", n_stop),
          chip("review:ok", "評等相符", total - n_stop - n_drift)]
    rows.append(f'<div class="chips" id="chips-review" data-dim="review" role="group" aria-label="' + GROUP_LABEL["review"] + '">'
                f'<span class="clabel">狀態</span>{"".join(cs)}</div>')
    # 排序:依 .verdict 的距目標價 %(每日以最新收盤重算)由前端排序,不帶計數
    cs = [chip("all", "最新分析", None, True),
          chip("sort:up-desc", "上檔空間 高→低", None),
          chip("sort:up-asc", "上檔空間 低→高", None)]
    rows.append(f'<div class="chips" id="chips-sort" data-dim="sort" role="group" aria-label="' + GROUP_LABEL["sort"] + '">'
                f'<span class="clabel">排序</span>{"".join(cs)}</div>')

    js = ("(function(){var t=document.querySelector('.chipmore');if(!t)return;"
          "t.onclick=function(){var g=document.getElementById(t.dataset.more);"
          "var open=g.classList.toggle('expanded');"
          "t.setAttribute('aria-expanded',open);"
          "t.textContent=open?'收合':'＋'+t.dataset.n+' 更多';};})();")
    return f'<div class="filters">{"".join(rows)}</div><script>{js}</script>'


def _cal_routine_type(ev_text):
    """常態(全體適用)事件分類。個股專屬催化劑回傳 None。

    月營收/法說會是全台上市櫃普遍的制度性揭露,同一天常有數十檔同時觸發,
    逐檔列出只會灌爆版面且無差異化資訊,故聚合成單列。
    """
    if "營收" in ev_text:
        return "月營收公告"
    if "法說" in ev_text or "財報" in ev_text:
        return "法說會/財報"
    return None


def _cal_datetag(d, today, approx):
    """日期標籤:逾期紅、7 天內琥珀、其餘灰。"""
    delta = (d - today).days
    ds = d.strftime("%m/%d") + ("(約)" if approx else "")
    if delta < 0:
        return f'<span class="due">{ds}</span>'
    if delta <= 7:
        return f'<span class="soon">{ds}</span>'
    return f'<span style="color:var(--muted)">{ds}</span>'


def routine_fill_events(cal_events, stocks, today):
    """替「沒有任何未來事件」的台股補一筆常態驗證點(下一次月營收法定期限,每月 10 日)。

    只在產生月曆時動態補上、不寫回 calendar.json:一旦重分析登記了真正的驗證點,
    這筆自動補登就自然消失,不會留下需要人工清理的殘骸。美股沒有月營收制度,不補。
    """
    has_future = set()
    for e in cal_events:
        try:
            if datetime.strptime(e["date"], "%Y-%m-%d").date() >= today:
                has_future.add(e.get("code"))
        except (ValueError, KeyError):
            continue
    if today.day <= 10:
        due = date(today.year, today.month, 10)
    else:
        due = date(today.year + 1, 1, 10) if today.month == 12 else date(today.year, today.month + 1, 10)
    rev_month = 12 if due.month == 1 else due.month - 1
    out = []
    for code, meta in stocks.items():
        if meta.get("market") == "us" or code in has_future:
            continue
        out.append({"date": due.isoformat(), "code": code, "approx": True,
                    "event": f"{rev_month}月營收公告(法定期限;自動補登,該股目前無個股專屬驗證點)"})
    return out


# 月營收自動比對後,日曆上的標示
REV_MARK = {"ok": "已公布,達到門檻", "near": "已公布,略低於門檻", "miss": "已公布,明顯低於門檻",
            "beat": "已公布,明顯高於門檻", "manual": "已公布,沒有可直接比對的門檻"}


def build_calendar_html(cal_events, stocks, dispo, today, revenue=None):
    events = []
    for e in cal_events:
        try:
            d = datetime.strptime(e["date"], "%Y-%m-%d").date()
        except ValueError:
            continue
        events.append((d, e.get("code", ""), e.get("event", ""), bool(e.get("approx"))))
    # 處置迄日(僅已分析個股)
    # 已在 calendar.json 手動登記處置事件的 (代號, 日期) 不重複產生
    manual_dispo = {(d, code) for d, code, ev, _ in events if "處置" in ev}
    for code, dd in dispo.items():
        if code in stocks and dd.get("end"):
            try:
                m, day = dd["end"].split("/")
                dt = date(today.year, int(m), int(day))
                # 僅在明顯跨年時(相差逾半年)才推到明年;
                # 近期已期滿的處置就是結束了,不可誤推成一年後
                if (today - dt).days > 180:
                    dt = date(today.year + 1, int(m), int(day))
                if dt < today:      # 已期滿 → 不再列入
                    continue
                if (dt, code) in manual_dispo:
                    continue
                events.append((dt, code, f"處置期滿(恢復正常撮合,現為{dd['auction']})", False))
            except (ValueError, IndexError):
                pass
    # 只保留:未來事件 + 過去 14 天內(逾期=待驗證)
    kept = [x for x in events if (x[0] - today).days >= -14]
    n_old = sum(1 for x in events if (x[0] - today).days < -14
                and not revenue_for(revenue, x[1], x[0], x[2]))   # 逾 14 天仍未驗證:不列出,但要說有幾筆,不能無聲消失
    upd = today.strftime("%Y/%m/%d")
    if not kept:
        return (f'<div class="cal"><h3>📅 催化劑日曆(自動更新 {upd})</h3>'
                f'<div style="color:var(--muted);font-size:12.5px">近期無待驗證事件</div></div>')

    # ── 事件分層 ────────────────────────────────────────────────
    # 同日同類型且 >=3 檔的常態事件 → 聚合成一列(可展開);其餘照個股列出
    routine, solo = {}, []
    for d, code, ev, approx in kept:
        t = _cal_routine_type(ev)
        if t:
            routine.setdefault((d, t), []).append((code, ev, approx))
        else:
            solo.append((d, code, ev, approx))
    aggs = []
    for (d, t), items in routine.items():
        if len(items) >= 3:
            aggs.append((d, t, items))
        else:
            for code, ev, approx in items:
                solo.append((d, code, ev, approx))

    # ── 每日事件計數(供月曆格子畫圓點)────────────────────────
    daymap = {}
    for d, code, ev, approx in solo:
        e = daymap.setdefault(d, {"solo": 0, "agg": 0, "due": False})
        e["solo"] += 1
        if (d - today).days < 0:
            e["due"] = True
    for d, t, items in aggs:
        e = daymap.setdefault(d, {"solo": 0, "agg": 0, "due": False})
        e["agg"] += 1
        if (d - today).days < 0:
            e["due"] = True

    def stock_link(code):
        name = stocks.get(code, {}).get("name", code)
        href = stocks.get(code, {}).get("file", "")
        mk = " US" if stocks.get(code, {}).get("market") == "us" else ""
        if not href:
            return f"{name} {code}{mk}"
        return f'<a href="{href}">{name} {code}{mk}</a>'

    # ── 逐月產生:月曆網格 + 該月事件清單 ──────────────────────
    months = sorted({(d.year, d.month) for d in daymap})
    cur = (today.year, today.month)
    if cur not in months:
        months.append(cur)
        months.sort()
    dows = ["日", "一", "二", "三", "四", "五", "六"]
    panels = []
    for y, m in months:
        first = date(y, m, 1)
        nxt = date(y + 1, 1, 1) if m == 12 else date(y, m + 1, 1)
        ndays = (nxt - first).days
        lead = (first.weekday() + 1) % 7  # 週日起算
        cells = ['<div class="dow">%s</div>' % w for w in dows]
        cells += ['<div class="calcell pad"></div>'] * lead
        for dd in range(1, ndays + 1):
            d = date(y, m, dd)
            info = daymap.get(d)
            klass = "calcell"
            dots = ""
            if info:
                klass += " has"
                bits = ""
                if info["solo"]:
                    bits += '<i class="%s"></i>' % ("p" if info["due"] else "k")
                if info["agg"]:
                    bits += '<i class="r"></i>'
                dots = f'<span class="caldots">{bits}</span>'
            if d == today:
                klass += " today"
            if info:
                cells.append(f'<button type="button" class="{klass}" data-d="{d.isoformat()}" '
                             f'aria-expanded="false" aria-label="{m}月{dd}日,{info["solo"] + info["agg"]} 項事件">'
                             f'<span>{dd}</span>{dots}</button>')
            else:
                cells.append(f'<div class="{klass}"><span>{dd}</span>{dots}</div>')
        grid = f'<div class="calgrid">{"".join(cells)}</div>'

        rows = []
        month_items = [(d, "solo", code, ev, approx) for d, code, ev, approx in solo
                       if (d.year, d.month) == (y, m)]
        month_items += [(d, "agg", t, items, None) for d, t, items in aggs
                        if (d.year, d.month) == (y, m)]
        for it in sorted(month_items, key=lambda x: (x[0], x[1])):
            d = it[0]
            if it[1] == "solo":
                _, _, code, ev, approx = it
                overdue = ((d - today).days < 0)
                rev = revenue_for(revenue, code, d, ev)
                tail = (f' <span style="color:var(--muted)">{REV_MARK[rev["state"]]}</span>' if rev else
                        f' <span class="due">已過{(today - d).days}天,待驗證</span>' if overdue else "")
                rows.append(
                    f'<div class="calrow" data-d="{d.isoformat()}">'
                    f'<span class="caldate">{_cal_datetag(d, today, approx)}</span>'
                    f'<span class="calbody">{stock_link(code)} — {ev}{tail}</span></div>')
            else:
                _, _, t, items, _ = it
                approx_any = any(a for _, _, a in items)
                done = {c: revenue_for(revenue, c, d, ev) for c, ev, _ in items}
                n_done = sum(1 for r in done.values() if r)
                groups = {}
                for c in sorted(done):
                    groups.setdefault(done[c]["state"] if done[c] else "", []).append(stock_link(c))
                # 有公布的依結果分組(明顯偏離的在前),還沒公布的放最後
                tags = "".join((f'<small>{REV_MARK.get(st, "尚未公布")} · {len(groups[st])} 檔</small>' if n_done else "")
                               + "".join(groups[st])
                               for st in ("miss", "beat", "near", "ok", "manual", "") if st in groups)
                rows.append(
                    f'<details class="calrow calagg" data-d="{d.isoformat()}">'
                    f'<summary><span class="caldate">{_cal_datetag(d, today, approx_any)}</span>'
                    f'<span class="calbody"><span class="calcaret">▸</span> {t}'
                    f' · <b>{len(items)}</b> 檔追蹤中{f",已公布 {n_done} 檔" if n_done else ""}</span></summary>'
                    f'<div class="caltags">{tags}</div></details>')
        ndays_evt = len({d for d in daymap if (d.year, d.month) == (y, m)})
        hint = (f'點選上方有標記的日期查看事件(本月 {ndays_evt} 天有事件)'
                if ndays_evt else '本月無事件')
        hidden = "" if (y, m) == cur else " hidden"
        panels.append(
            f'<div class="calpanel" data-m="{y}-{m:02d}"{hidden}>{grid}'
            f'<div class="calhint">{hint}</div>'
            f'<div class="callist">{"".join(rows)}</div></div>')

    n_solo, n_agg_stocks = len(solo), sum(len(i) for _, _, i in aggs)
    # 載入時自動選取「最近一個有事件的日期」:優先未來最近,全過期則取最後一筆
    upcoming = sorted(d for d in daymap if d >= today)
    init_d = upcoming[0] if upcoming else max(daymap)
    js = (
        "(function(){var c=document.getElementById('calwrap');if(!c)return;"
        "var ps=c.querySelectorAll('.calpanel'),i=0;"
        "ps.forEach(function(p,k){if(!p.hasAttribute('hidden'))i=k;});"
        # 收合:清掉選取狀態、隱藏事件清單、還原提示行
        "function clr(){"
        "c.querySelectorAll('.calcell.sel').forEach(function(x){x.classList.remove('sel');x.setAttribute('aria-expanded','false');});"
        "c.querySelectorAll('.calrow.show').forEach(function(x){"
        "x.classList.remove('show');if(x.tagName==='DETAILS')x.open=false;});"
        "c.querySelectorAll('.callist.on').forEach(function(x){x.classList.remove('on');});"
        "c.querySelectorAll('.calhint').forEach(function(x){x.hidden=false;});}"
        "function show(k){i=Math.max(0,Math.min(ps.length-1,k));"
        "ps.forEach(function(p,j){p.hidden=(j!==i);});clr();"
        "var m=ps[i].dataset.m.split('-');"
        "c.querySelector('.calmon').textContent=m[0]+'年'+parseInt(m[1],10)+'月';"
        "c.querySelector('[data-nav=prev]').disabled=(i===0);"
        "c.querySelector('[data-nav=next]').disabled=(i===ps.length-1);}"
        "c.querySelector('[data-nav=prev]').onclick=function(){show(i-1);};"
        "c.querySelector('[data-nav=next]').onclick=function(){show(i+1);};"
        "var tb=c.querySelector('[data-nav=today]');if(tb)tb.onclick=function(){"
        "ps.forEach(function(p,j){if(p.dataset.m==='" + f"{cur[0]}-{cur[1]:02d}" + "')show(j);});};"
        # 選取某日:展開當日事件
        "function pick(cell){var p=ps[i];cell.classList.add('sel');cell.setAttribute('aria-expanded','true');"
        "p.querySelector('.calhint').hidden=true;"
        "p.querySelector('.callist').classList.add('on');"
        "p.querySelectorAll('.calrow[data-d=\"'+cell.dataset.d+'\"]').forEach("
        "function(r){r.classList.add('show');});}"
        # 點日期:展開當日事件;再點同一天則收合
        "c.addEventListener('click',function(e){var cell=e.target.closest('.calcell.has');"
        "if(!cell)return;var was=cell.classList.contains('sel');clr();"
        "if(!was)pick(cell);});"
        # 載入時自動選取最近一個有事件的日期
        "var initD='" + init_d.isoformat() + "';"
        "ps.forEach(function(p,j){if(p.dataset.m==='" + f"{init_d.year}-{init_d.month:02d}" + "')i=j;});"
        "show(i);"
        "var ic=ps[i].querySelector('.calcell.has[data-d=\"'+initD+'\"]');if(ic)pick(ic);"
        "})();")

    legend = ('<span class="callegend">'
              '<span><i style="background:var(--amber)"></i>個股催化劑</span>'
              '<span><i style="background:var(--muted);opacity:.75"></i>常態(月營收/法說)</span>'
              '</span>')
    head = (f'<div class="calhead">'
            f'<button class="calnav" data-nav="prev" type="button" aria-label="上個月">‹</button>'
            f'<span class="calmon">{cur[0]}年{cur[1]}月</span>'
            f'<button class="calnav" data-nav="next" type="button" aria-label="下個月">›</button>'
            f'<button class="calnav" data-nav="today" type="button">今日</button>{legend}</div>')
    foot = (f'<div class="calmore">共 {n_solo} 筆個股專屬催化劑;'
            f'月營收/法說會等常態事件已聚合為 {len(aggs)} 列(涵蓋 {n_agg_stocks} 檔次)。'
            f'點月曆日期展開當日事件,再點一次收合。'
            + (f'另有 {n_old} 筆驗證點已過期超過 14 天,尚未回頭驗證。' if n_old else "") + '</div>')
    return (f'<div class="cal" id="calwrap"><h3>📅 催化劑日曆(自動更新 {upd})</h3>'
            f'{head}{"".join(panels)}{foot}</div><script>{js}</script>')


def build_summary_html(stocks, prices, today):
    """首頁開頭一行:價格各到哪一天、多少檔的分析已經過期。讓「價格新、分析舊」一眼看得出來。"""
    def latest(us):
        ds = [str(prices[c].get("date") or "") for c, m in stocks.items()
              if c in prices and (m.get("market") == "us") == us and prices[c].get("close") is not None]
        d = max(ds, default="")
        return f"{d[4:6]}/{d[6:8]}" if len(d) == 8 else "查無"
    ages = [age_days(m["analysis_date"], today) for m in stocks.values()]
    old = sum(1 for a in ages if a is not None and a > 30)
    need = sum(1 for c, m in stocks.items() if review_state(m, (prices.get(c) or {}).get("close"))[0])
    miss = sum(1 for c in stocks if (prices.get(c) or {}).get("close") is None)
    return (f'<div class="sub">收盤價:台股 {latest(False)}、美股 {latest(True)}(更新於 {today.strftime("%Y/%m/%d")})。'
            f'共 {len(stocks)} 檔,其中 <b>{old}</b> 檔的分析超過 30 天、<b>{need}</b> 檔評等待重評'
            + (f'、<b>{miss}</b> 檔抓不到收盤價' if miss else "")
            + '。現價每天更新,目標價與評等停在各檔的資料日。</div>')


def main():
    today = datetime.now(TAIPEI).date()
    stocks = json.load(open(STOCKS_JSON, encoding="utf-8"))
    stocks.pop("_comment", None)
    bad = {c: m.get("market") for c, m in stocks.items() if m.get("market") not in ("twse", "tpex", "us")}
    if bad:
        sys.exit(f"unknown market values: {bad}")
    cal = json.load(open(CAL_JSON, encoding="utf-8"))

    twse_date, twse = fetch_twse_closes()
    tpex_date, tpex = fetch_tpex_closes()
    us_codes = [c for c, m in stocks.items() if m["market"] == "us"]
    splits = {}
    us = fetch_us_closes(us_codes, splits) if us_codes else {}
    # 顯示用:分析日之後有股票分割的,價位先換算到分割後(stocks.json 保留原值,等重新分析時改)
    shown = {c: apply_split(m, split_factor(splits.get(c), m["analysis_date"])) for c, m in stocks.items()}
    dispo, attn, dispo_date = load_dispo()
    tag_sup = load_tags_supplement()
    revenue = load_revenue()

    s = open(INDEX, encoding="utf-8").read()
    prices = {}

    for code, meta in shown.items():
        if meta["market"] == "us":
            got = us.get(code)
            # 來源是浮點數(87.31500244),四捨五入到分
            close, pdate = (round(got[1] + 1e-9, 2), got[0]) if got else (None, "")
        else:
            close = (tpex if meta["market"] == "tpex" else twse).get(code)
            pdate = tpex_date if meta["market"] == "tpex" else twse_date
        prices[code] = {"close": close, "date": pdate,
                        "analysis_price": meta["analysis_price"],
                        "analysis_date": meta["analysis_date"]}
        if meta.get("split_factor"):
            prices[code]["split_factor"] = meta["split_factor"]
        # fresh div
        fresh = build_fresh_html(meta, close, pdate, today)
        s = re.sub(rf'(<div class="fresh" data-code="{re.escape(code)}">).*?(</div>)',
                   lambda m: m.group(1) + fresh + m.group(2), s, count=1, flags=re.S)
        # verdict 動態列(index 卡片版)
        vd = build_verdict_html(meta, close)
        s = re.sub(rf'(<div class="verdict" data-code="{re.escape(code)}">).*?(</div>)',
                   lambda m: m.group(1) + vd + m.group(2), s, count=1, flags=re.S)
        # dispo badge(autodispo span 是 badges 列最後一個元素,以 </span></div> 為右界確保冪等)
        badge = build_dispo_badge(code, dispo, attn, meta["market"])
        s = re.sub(rf'(<span class="autodispo" data-code="{re.escape(code)}">).*?(</span></div>)',
                   lambda m: m.group(1) + badge + m.group(2), s, count=1, flags=re.S)
        # tags = stocks.json + 處置股庫補充(merge, keep order, dedupe)。
        # 無論該股有無補充標籤都重寫,確保 stocks.json 是唯一真相來源
        # (先前只在有補充時才寫,導致 json 加了標籤卻沒同步到卡片)。
        merged = list(dict.fromkeys(meta["tags"] + tag_sup.get(code, [])))
        s = re.sub(rf'(data-code="{re.escape(code)}" data-tags=")[^"]*(")',
                   lambda m: m.group(1) + " ".join(merged) + m.group(2), s, count=1)
        # data-review:評等是否待重評(stop/drift/空),供首頁篩選與徽章降色;每日依最新收盤重寫
        rv = review_state(meta, close)[0]
        def _set_review(m, rv=rv):
            tag = re.sub(r' data-review="[^"]*"', "", m.group(0))
            return tag[:-1] + f' data-review="{rv}">'
        s = re.sub(rf'<a class="item"[^>]*data-code="{re.escape(code)}"[^>]*>', _set_review, s, count=1)
        # data-concl 由 rating 驅動,避免篩選條件與結論卡評等各說各話
        s = re.sub(rf'(data-code="{re.escape(code)}" data-tags="[^"]*" data-concl=")[^"]*(")',
                   lambda m: m.group(1) + meta["rating"] + m.group(2), s, count=1)

    cal_events = cal.get("events", [])
    auto_events = routine_fill_events(cal_events, stocks, today)
    cal_html = build_calendar_html(cal_events + auto_events, stocks, dispo, today, revenue)
    s = re.sub(r'<!--CALENDAR_START-->.*?<!--CALENDAR_END-->',
               "<!--CALENDAR_START-->\n" + cal_html + "\n<!--CALENDAR_END-->", s, flags=re.S)

    chips_html = build_chips_html(shown, prices)
    s = re.sub(r'<!--CHIPS_START-->.*?<!--CHIPS_END-->',
               "<!--CHIPS_START-->\n" + chips_html + "\n<!--CHIPS_END-->", s, flags=re.S)

    s = re.sub(r'<!--SUMMARY_START-->.*?<!--SUMMARY_END-->',
               lambda m: "<!--SUMMARY_START-->" + build_summary_html(shown, prices, today) + "<!--SUMMARY_END-->",
               s, flags=re.S)
    open(INDEX, "w", encoding="utf-8").write(s)

    dash_filled, dash_missing = fill_dashboard_dispo(stocks, dispo, attn, dispo_date)
    vd_filled, vd_missing = fill_dashboard_verdict(shown, prices, today, revenue)
    # 任何已登記美股缺漏(全滅或部分)都必須讓 workflow 轉紅,見 us_errors()。
    # 刻意不在此 sys.exit(1):那會讓 workflow 跳過 commit 步驟,連當天台股更新一起丟掉。
    # 由 workflow 在 push 之後讀這個欄位決定成敗。
    errors = us_errors(us_codes, us)
    json.dump({"updated": today.isoformat(), "errors": errors, "prices": prices},
              open(PRICES_JSON, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    got = sum(1 for v in prices.values() if v["close"] is not None)
    print(f"done: prices {got}/{len(prices)} | us {len(us)}/{len(us_codes)} | dispo hits "
          f"{sum(1 for c in stocks if c in dispo)} | attn hits {sum(1 for c in stocks if c in attn)}"
          f" | 個股頁徽章 {dash_filled} 份(名單日期 {dispo_date or '查無'})"
          f" | 結論卡 {vd_filled}/{len(stocks)} 份"
          + f" | 日曆自動補登 {len(auto_events)} 檔"
          + (f" | 結論卡缺佔位 {vd_missing}" if vd_missing else "")
          + (f" | 個股頁未處理 {dash_missing}" if dash_missing else "")
          + (f" | ERRORS {errors}" if errors else ""))


if __name__ == "__main__":
    main()
