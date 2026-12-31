#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""月營收自動比對:一次抓全市場月營收,對照 data/calendar.json 裡各檔「N 月營收」驗證點寫的門檻。

結果寫進 data/revenue.json(每日排程跑),update_freshness.py 把它顯示在個股頁與日曆。
只做「數字有沒有達到門檻」這種機械比對;差距明顯的才需要重新分析,內文不會自動改。

來源:公開資訊觀測站的每月彙總頁(申報期間陸續補上),抓不到再用證交所、櫃買的 OpenAPI(較晚更新)。
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import update_freshness as uf          # noqa: E402

MOPS = "https://mopsov.twse.com.tw/nas/t21/{mkt}/t21sc03_{roc}_{m}_{kind}.html"   # kind 0=本國 1=外國(KY)
OPENAPI = ("https://openapi.twse.com.tw/v1/opendata/t187ap05_L",
           "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O")
NEAR_PCT = -5.0        # 低於門檻但差不到 5%:只標示
BEAT_PCT = 25.0        # 高於門檻 25% 以上:原本的假設可能太保守
PAUSE_SEC = 3          # 每頁之間停幾秒
OUT = os.path.join(uf.BASE, "data", "revenue.json")

_N = r"([\d,]+(?:\.\d+)?) ?億元"
# 依序比對,第一個符合的就是門檻。「即 12 月達 505 億元」要優先,因為前半句寫的是整季數字
_RULES = [re.compile(p) for p in (
    r"即 ?\d{1,2} ?月(?:約|達|須達|要達)? ?" + _N,
    r"^(?:[^,;。]*?)(?:不低於|維持|回到|達到|需要約|需約|需要|高於) ?約? ?" + _N,
    r"高於 ?\d{1,2} ?月的 ?" + _N,
    r"^低於 ?" + _N + r"(?:\([^)]*\))?代表",
)]
_EVENT = re.compile(r"(\d{1,2}) ?月(?:與 ?Q\d ?)?營收")


def event_month(ev):
    """「12 月營收…」驗證點 → 營收所屬月份 '2026-12';不是月營收事件回 None。"""
    m = _EVENT.search(ev.get("event", ""))
    try:
        d = date.fromisoformat(ev.get("date", ""))
    except ValueError:
        return None
    if not m:
        return None
    y, mo = (d.year - 1, 12) if d.month == 1 else (d.year, d.month - 1)
    return f"{y}-{mo:02d}" if int(m.group(1)) == mo else None


def threshold(text):
    """從驗證點文字取出單月營收門檻(億元)。看不出單一數字、或比的不是營收(金控自結獲利)回 None。"""
    m = _EVENT.search(text)
    if not m or "自結" in text:
        return None
    body = re.sub(r"^\([^)]*\)", "", text[m.end():]).lstrip(":: ")
    body = re.sub(r"\([^)]*\)", "", body)
    for r in _RULES:
        k = r.search(body)
        if k:
            return float(k.group(1).replace(",", ""))
    return None


def parse_mops(text):
    """彙總頁 → {代號: (當月, 上月, 去年同月)},單位千元。"""
    out = {}
    for row in re.findall(r"<tr[^>]*>(.*?)(?=<tr|</table)", text, re.S | re.I):
        c = [re.sub(r"<[^>]+>", "", x).replace("&nbsp;", "").strip()
             for x in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S | re.I)]
        if len(c) >= 10 and re.fullmatch(r"\d{4}", c[0]):
            try:
                out[c[0]] = tuple(int(x.replace(",", "")) for x in c[2:5])
            except ValueError:
                pass
    return out


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (research-notes-updater)"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


def fetch_month(month, want=None):
    """某月營收 {代號: (當月, 上月, 去年同月)}。還沒公布或全部抓不到回空 dict。

    want: 只需要這幾檔時傳入,都拿到就不再抓下一頁。"""
    y, m = map(int, month.split("-"))
    roc, out = y - 1911, {}

    def openapi(url):
        return {r["公司代號"]: (int(r["營業收入-當月營收"]), int(r["營業收入-上月營收"]), int(r["營業收入-去年當月營收"]))
                for r in json.loads(_get(url)) if r.get("資料年月") == f"{roc}{m:02d}"}

    jobs = [(MOPS.format(mkt=k, roc=roc, m=m, kind=n), lambda u: parse_mops(_get(u).decode("big5", "ignore")))
            for n in (0, 1) for k in ("sii", "otc")] + [(u, openapi) for u in OPENAPI]
    for url, read in jobs:
        if want and set(want) <= set(out):
            break
        for i in range(2):
            try:
                out = {**read(url), **out}
                break
            except (OSError, ValueError, KeyError) as e:
                if i:
                    print(f"WARN 月營收 {month} 抓不到(未公布或連線失敗) {url}: {e}", file=sys.stderr)
            time.sleep(PAUSE_SEC * 2)            # 連續抓太快會被轉址(307),放慢就好
        time.sleep(PAUSE_SEC)
    return out


def judge(event, row):
    """一筆營收對照驗證點。state: ok 達標/near 略低/miss 明顯低於/beat 明顯高於/manual 沒有可比的單一門檻。"""
    cur, prev, yago = row
    rev = round(cur / 1e5, 2)                    # 與內文同樣取到小數兩位再比,免得「持平」被判成略低
    need = threshold(event)
    # 門檻離上月營收太遠,多半是解析錯(抓到整季數字),交給人看
    if need and prev and not 0.4 <= need / (prev / 1e5) <= 2.5:
        need = None
    gap = round((rev / need - 1) * 100, 4) if need else None
    state = ("manual" if gap is None else "miss" if gap < NEAR_PCT else "near" if gap < 0
             else "beat" if gap >= BEAT_PCT else "ok")
    r1 = lambda v: None if v is None else round(v, 1)
    return {"rev": rev, "mom": r1((cur / prev - 1) * 100 if prev > 0 else None),
            "yoy": r1((cur / yago - 1) * 100 if yago > 0 else None), "need": need, "gap": r1(gap), "state": state}


def update(events, old, today, fetch=fetch_month):
    """old: 上次的 {"stocks": {代號: 結果}}。已有結果的沿用;驗證點被拿掉的一併清掉。"""
    old = (old or {}).get("stocks") or {}
    out, todo = {}, {}
    for ev in events:
        month, code = event_month(ev), ev.get("code")
        if not month or month >= today.strftime("%Y-%m"):
            continue
        o = old.get(code)
        if o and o.get("month") == month and o.get("event") == ev["event"]:
            out[code] = o
        else:
            todo.setdefault(month, []).append(ev)
    failed = []
    for month, evs in sorted(todo.items()):
        rows = fetch(month, [e["code"] for e in evs])
        if not rows:
            failed.append(month)
        for ev in evs:
            if ev["code"] in rows:
                out[ev["code"]] = {"month": month, "event_date": ev["date"], "event": ev["event"],
                                   "seen": today.isoformat(), **judge(ev["event"], rows[ev["code"]])}
    return {"updated": today.isoformat(), "no_data": failed, "stocks": {c: out[c] for c in sorted(out)}}


STATE_TXT = {"ok": "達到門檻", "near": "略低於門檻", "miss": "明顯低於門檻", "beat": "明顯高於門檻"}


def line(r):
    """個股頁用的一行說明(純文字)。"""
    mo = int(r["month"][5:])
    chg = "、".join(f"{k} {r[f]:+.1f}%" for k, f in (("月", "mom"), ("年", "yoy")) if r.get(f) is not None)
    s = f"{mo} 月營收 {r['rev']:,.4g} 億元" if r["rev"] < 1000 else f"{mo} 月營收 {r['rev']:,.0f} 億元"
    s += f"({chg})" if chg else ""
    if r.get("need"):
        s += f",{STATE_TXT[r['state']]} {r['need']:,g} 億元({r['gap']:+.1f}%)"
    return s + "。程式自動比對,內文尚未改寫"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=OUT, help="另寫到別的檔案(不動 data/revenue.json)")
    args = ap.parse_args()
    events = json.load(open(uf.CAL_JSON, encoding="utf-8")).get("events", [])
    try:
        old = json.load(open(OUT, encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    res = update(events, old, datetime.now(uf.TAIPEI).date())
    if args.out == OUT and res["stocks"] == (old.get("stocks") or {}) and old:
        print("月營收:沒有新資料")
        return
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
        f.write("\n")
    cnt = {}
    for r in res["stocks"].values():
        cnt[r["state"]] = cnt.get(r["state"], 0) + 1
    print(f"月營收:已比對 {len(res['stocks'])} 檔 {cnt}" + (f";尚無資料 {res['no_data']}" if res["no_data"] else ""))


if __name__ == "__main__":
    main()
