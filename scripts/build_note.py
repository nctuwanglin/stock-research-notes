#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
由 data/notes/<代號>.json 產生個股頁、首頁卡片、stocks.json 與 calendar.json 的對應條目。

同一個數字(現價、目標價、停損、評等、日期)只在 note JSON 出現一次,其餘位置全部由這裡推導,
所以不會再有「首頁與內頁不一致」「停損三處不同」這類手工同步錯誤。

用法:
    python3 scripts/build_note.py 2330 NVDA      # 產生指定個股(卡片依參數順序移到首頁最上方)
    python3 scripts/build_note.py --all          # 重建全部 note(不改變首頁卡片順序)
    python3 scripts/build_note.py --check        # 只檢查:重建結果與現有檔案的靜態內容是否一致
    python3 scripts/build_note.py 2330 --copy DIR  # 另存一份 <公司名><代號>_分析儀表板.html 到 DIR
產生後接著跑 update_freshness.py / update_chips.py,會填入現價、處置狀態與三大法人。

文字欄位可用 {price} {target} {up} {stop} {down} {rr} {lo} {hi} {mult} {eps} 等代入推導值,
**粗體** 會轉成 <b>;其餘一律跳脫,外部文字不會變成標籤。
"""
import argparse
import html as H
import json
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import update_freshness as uf  # noqa: E402

BASE = uf.BASE
NOTES = os.path.join(BASE, "data", "notes")
CSS = os.path.join(BASE, "scripts", "note.css")
RATE = {"buy": ("偏多", "green"), "hold": ("中性", "amber"), "avoid": ("觀望", "red")}
VAL_CLS = {"便宜": "green", "合理偏低": "green", "合理": "amber", "合理偏高": "amber", "偏貴": "red"}
SCN = [("Bear", "Bear(3~6月)", "red"), ("Base", "Base(6~12月)", "amber"),
       ("Bull", "Bull(12~18月)", "green"), ("Stretched", "Stretched(24月)", "purple")]
MIN_RR_BUY = 1.5


def step_of(v, us):
    """報價檔位:台股升降單位;美股 100 元以上取整數、以下取 0.5。"""
    if us:
        return 1 if v >= 100 else 0.5
    return next(s for lim, s in ((10, .01), (50, .05), (100, .1), (500, .5), (1000, 1), (1e9, 5)) if v < lim)


def tick(v, us):
    """把推導價位收斂到可交易的檔位。"""
    step = step_of(v, us)
    return round(round(v / step) * step, 2)


def g(v):
    return f"{v:.2f}".rstrip("0").rstrip(".")


def price_text(v, us):
    """「現價」卡的數字:台股去掉多餘的 0,美股固定兩位小數。"""
    return f"${v:,.2f}" if us else f"{v:,.2f}".rstrip("0").rstrip(".")


def pct(a, b):
    return (a / b - 1) * 100


def derive(n):
    """由 note 推導所有衍生數字;並擋下違反評等規則的輸入。"""
    us = n["market"] == "us"
    p, a = n["price"], n["anchor"]
    d = {"us": us, "cur": "$" if us else ""}
    d["lo"], d["hi"] = tick(a["eps"] * a["lo"], us), tick(a["eps"] * a["hi"], us)
    d["target"] = tick(a["eps"] * a["mid"], us)
    d["up"], d["down"] = pct(d["target"], p), pct(n["stop"], p)
    d["rr"] = d["up"] / -d["down"] if d["down"] < 0 else float("nan")
    d["mult"] = p / a["eps"]
    d["implied"] = p / a["mid"]
    scn = []
    for (key, label, cls), s in zip(SCN, [n["scenarios"][k] for k in ("bear", "base", "bull", "stretched")]):
        if key == "Base":
            s = {**s, "eps": a["eps"], "lo": a["lo"], "hi": a["hi"]}
        lo, hi = tick(s["eps"] * s["lo"], us), tick(s["eps"] * s["hi"], us)
        mid = d["target"] if key == "Base" else (lo + hi) / 2
        scn.append({**s, "key": key, "label": label, "cls": cls, "plo": lo, "phi": hi, "mid": mid, "ret": pct(mid, p)})
    d["scn"] = scn
    errs = []
    if not a["lo"] <= a["mid"] <= a["hi"]:
        errs.append("錨點倍數須落在區間內")
    if n["stop"] >= p:
        errs.append(f"停損 {n['stop']} 不低於現價 {p}")
    r, up = n["rating"], d["up"]
    if r == "buy" and (up < 10 or d["rr"] < MIN_RR_BUY):
        errs.append(f"偏多需上檔≥10% 且報酬風險比≥{MIN_RR_BUY}(現為 {up:.1f}%、{d['rr']:.2f})")
    if r == "hold" and not -10 <= up <= 15:
        errs.append(f"中性需上檔 -10%~+15%(現為 {up:.1f}%)")
    if r == "avoid" and up > -10:
        errs.append(f"觀望需上檔≤-10%(現為 {up:.1f}%)")
    mids = [s["mid"] for s in scn]
    if mids != sorted(mids):
        errs.append(f"四情境中值未遞增:{mids}")
    if errs:
        raise ValueError(f"{n['code']}: " + ";".join(errs))
    return d


class Text:
    """代入推導值 + 跳脫 + **粗體**。未知的 {xxx} 直接報錯,避免佔位符殘留到線上。"""

    def __init__(self, n, d):
        c = d["cur"]
        self.v = {"price": c + g(n["price"]), "target": c + g(d["target"]), "stop": c + g(n["stop"]),
                  "lo": c + g(d["lo"]), "hi": c + g(d["hi"]), "up": f"{d['up']:+.1f}%", "down": f"{d['down']:+.1f}%",
                  "rr": f"{d['rr']:.1f}" if d["up"] > 0 else "不適用", "mult": f"{d['mult']:.1f}x", "eps": g(n["anchor"]["eps"]),
                  "mid": g(n["anchor"]["mid"]) + "x", "implied": g(round(d["implied"], 2))}

    def plain(self, s):
        def sub(m):
            if m.group(1) not in self.v:
                raise ValueError(f"未知代入欄位 {{{m.group(1)}}}:{s[:40]}")
            return self.v[m.group(1)]
        return re.sub(r"\{(\w+)\}", sub, str(s))

    def __call__(self, s):
        return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", H.escape(self.plain(s), quote=False))


def table(head, rows):
    """rows: [(tr_class, [(td_class, html), ...]), ...]"""
    out = "<tr>" + "".join(f"<th>{h}</th>" for h in head) + "</tr>"
    for tr, tds in rows:
        out += (f'<tr class="{tr}">' if tr else "<tr>") + "".join(
            (f'<td class="{c}">{x}</td>' if c else f"<td>{x}</td>") for c, x in tds) + "</tr>"
    # 四欄以內在手機上直接折行顯示,五欄以上才左右捲動(推導依據不該被藏在畫面外)
    return f'<div class="tw{" fit" if len(head) <= 4 else ""}"><table>{out}</table></div>'


def ret_cls(v):
    return "green" if v > 0.05 else ("red" if v < -0.05 else "muted")


def nice_scale(lo, hi):
    span = hi - lo
    step = 10 ** math.floor(math.log10(span)) / 2
    return math.floor((lo - span * .06) / step) * step if lo > span * .06 else 0, math.ceil((hi + span * .06) / step) * step


def ladder(n, d):
    vals = [s["mid"] for s in d["scn"]] + [n["price"]]
    lo, hi = nice_scale(min(vals), max(vals))
    pos = lambda v: 4 + (v - lo) / (hi - lo) * 92
    out, prev, raised = "", -99, False
    for s in d["scn"]:
        x = pos(s["mid"])
        raised = (x - prev < 15) and not raised
        prev = x
        # 靠邊的標籤夾在圖內,避免超出卡片
        out += (f'<div class="mark{" hi" if raised else ""}" style="left:{x:.1f}%"><div class="lbl">{s["label"]}</div>'
                f'<div class="price {s["cls"]}">{d["cur"]}{g(s["plo"])}~{g(s["phi"])}</div><div class="stem"></div>'
                f'<div class="dot" style="background:var(--{s["cls"]})"></div></div>\n')
    out += (f'<div class="mark below" style="left:{pos(n["price"]):.1f}%"><div class="arrow">▲</div>'
            f'<div class="price">{d["cur"]}{g(n["price"])}</div><div class="lbl">現價</div></div>')
    return f'<!-- 刻度 {g(lo)}~{g(hi)} -->\n<div class="ladder"><div class="scale"></div>\n{out}\n</div>'


def batches(n, d):
    """左側三批:停損上緣到現價下緣均分,彼此不重疊;中性評等把起點壓低 2%,不追價。"""
    us, p, st = d["us"], n["price"], n["stop"]
    top = p * (0.995 if n["rating"] == "buy" else 0.98)
    bot = max(st * 1.005, st + step_of(st, us))
    w = (top - bot) / 3
    out, hi = [], tick(top, us)
    for i, (lab, pos_) in enumerate((("第一批", 35), ("第二批", 35), ("第三批", 30))):
        lo = max(tick(top - w * (i + 1), us), tick(bot, us))
        out.append((lab, lo, hi, pos_))
        hi = round(lo - step_of(lo - 1e-9, us), 2)     # 下一批從低一檔開始,不重疊
    return out


def batch_mults(bs, eps):
    """分批價位換算的倍數區間。預設一位小數;同頁有任一批兩端顯示相同時,整頁改用兩位。"""
    k = 2 if any(lo != hi and f"{lo / eps:.1f}" == f"{hi / eps:.1f}" for _, lo, hi, _ in bs) else 1
    return [f"{lo / eps:.{k}f}~{hi / eps:.{k}f}x" for _, lo, hi, _ in bs]


def src_link(t, u):
    return f'<a href="{H.escape(u, quote=True)}" rel="noopener">{H.escape(t)}</a>' if u else H.escape(t)


def existing_regions(path, code):
    """重建時沿用由每日腳本填入的區塊,不讓籌碼/處置狀態退回空白。"""
    keep = {"autodispo": "", "dispostat": "狀態待下次盤後更新", "instflow": "三大法人資料於盤後自動更新"}
    if os.path.exists(path):
        s = open(path, encoding="utf-8").read()
        c = re.escape(code)
        for k, pat in (("autodispo", rf'<span class="autodispo" data-code="{c}">(.*?)</span></h1>'),
                       ("dispostat", rf'<span class="dispostat" data-code="{c}">([^<]*)</span>'),
                       ("instflow", rf'<div class="instflow" data-code="{c}">(.*?)</div>\n<!--/instflow-->')):
            m = re.search(pat, s, re.S)
            if m and m.group(1).strip():
                keep[k] = m.group(1)
    return keep


def slash(d):
    return d.replace("-", "/")


def build_page(n, d, close, keep):
    t, c, a, p, us = Text(n, d), d["cur"], n["anchor"], n["price"], d["us"]
    rl, rc = RATE[n["rating"]]
    code, name = n["code"], H.escape(n["name"])
    meta = to_meta(n, d)
    o = []
    w = o.append
    w(f'''<!DOCTYPE html>
<html lang="zh-TW">
<head>
<meta charset="UTF-8">
<meta name="robots" content="noindex, nofollow">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{name} ({code}) 股票分析儀表板</title>
<style>
{open(CSS, encoding="utf-8").read()}</style>
</head>
<body>
<!-- 本頁由 scripts/build_note.py 依 data/notes/{code}.json 產生,請改 JSON 後重建,不要直接改這個檔 -->
<a href="index.html" class="backhome">← 返回首頁</a>
<h1>{name} ({code}) <span class="badge {rc}">評等:{rl}</span><span class="autodispo" data-code="{code}">{keep["autodispo"]}</span></h1>
<div class="sub">{H.escape(n["sector"])}|股價為 {slash(n["price_date"])} 收盤{"(美東)" if us else ""}|財報資料到 {H.escape(n["fin_period"])}|製表 {slash(n["made"])}''' +
      ("" if us else f'|<span class="dispostat" data-code="{code}">{keep["dispostat"]}</span>') + "</div>")
    w(f'<div class="keyline"><b>事件</b> {t(n["event"])}</div>')
    w(f'<div class="keyline"><b>估值</b> {n["valuation"]}|{t(n["valuation_why"])}</div>')
    w(f'''<div class="verdictbox">
<div class="vtop"><span class="vtag">本站評等</span><span class="vrate {rc}">{rl}</span><span class="vtag">失效價 <span class="vstop">{c}{g(n["stop"])}</span>(收盤跌破即出場)</span><span class="vtag">報酬風險比 {t.v["rr"]}</span></div>
<div class="verdict" data-code="{code}">{uf.build_verdict_html(meta, close)}</div>
<div class="vbasis"><b>怎麼算的:</b>{t(a["name"])} {c}{g(a["eps"])} × {g(a["lo"])}~{g(a["hi"])}x = {c}{g(d["lo"])}~{g(d["hi"])},取 {g(a["mid"])}x = <b>{c}{g(d["target"])}</b>。{t(a["why"])}</div>
</div>''')
    metric = H.escape(a.get("metric") or "EPS")   # 虧損公司用每股淨值當錨點
    pv = n["prev"]
    prl, prc = RATE[pv["rating"]]
    w('<nav class="toc" aria-label="本頁章節"><a href="#change">與上次差異</a><a href="#s1">催化劑</a><a href="#s2">估值</a>'
      '<a href="#s3">風險報酬</a><a href="#plan">交易計畫</a><a href="#sum">三句話總結</a></nav>')
    w(f'<h2 id="change">與上次分析的差異</h2>')
    pup = pct(pv["target"], pv["price"])
    w(table(["項目", f'上次<br>{slash(pv["date"])}', f'本次<br>{slash(n["price_date"])}', "變化"], [
        ("", [("", "分析基準價"), ("n", c + g(pv["price"])), ("n", c + g(p)), (ret_cls(pct(p, pv["price"])), f'{pct(p, pv["price"]):+.1f}%')]),
        ("", [("", "目標價"), ("n", c + g(pv["target"])), ("n", c + g(d["target"])), (ret_cls(pct(d["target"], pv["target"])), f'{pct(d["target"], pv["target"]):+.1f}%')]),
        ("", [("", "分析當時的上檔"), ("n", f"{pup:+.1f}%"), ("n", f'{d["up"]:+.1f}%'), ("", "—")]),
        ("", [("", "失效價"), ("n", c + g(pv["stop"])), ("n", c + g(n["stop"])), ("", t(pv["stop_note"]))]),
        ("", [("", "評等"), (prc, prl), (rc, rl), ("", "不變" if pv["rating"] == n["rating"] else "調整")]),
    ]))
    if pv.get("split"):
        w(f'<div class="note">上次價位已依股票分割換算:{t(pv["split"])}</div>')
    w(f'<div class="flow"><b>為什麼改:</b>{t(n["change_why"])}</div>')
    if n.get("holder"):
        w(f'<div class="flow warn"><b>已持有者留意:</b>{t(n["holder"])}</div>')
    w('<div class="grid cards6">')
    for x in n["cards"]:
        if x[0] == "現價":                       # 由 price 產生,不用手填(手填曾和基準價對不上)
            x = [x[0], price_text(p, us), *x[2:]]
        w(f'<div class="card"><div class="label">{t(x[0])}</div><div class="value {x[3] if len(x) > 3 else ""}">{t(x[1])}</div><div class="note">{t(x[2])}</div></div>')
    w("</div>")
    if n.get("impact"):
        im = n["impact"]
        w(f'<h2>⓪ 事件影響分析</h2><div class="flow">{t(im["text"])}</div>')
        if im.get("rows"):
            w(table(["項目", "事件前", "事件後"], [("", [("", t(x)) for x in r]) for r in im["rows"]]))
    w('<h2 id="s1">① 催化劑分析 — 為什麼漲/跌?</h2><ul class="timeline">')
    for x in n["timeline"]:
        link = f' <span class="src">[{src_link("來源", x[2])}]</span>' if len(x) > 2 and x[2] else ""
        w(f'<li><span class="date">{H.escape(x[0])}</span>{t(x[1])}{link}</li>')
    w(f'</ul><div class="flow"><b>一句話:</b>{t(n["one1"])}</div>')
    w('<div class="twocol">')
    for title, key in (("多方論點", "bull"), ("空方論點", "bear")):
        w(f"<div><h3>{title}</h3>" + "".join(
            f'<div class="quote">{t(x[0])}<div class="src">— {src_link(x[1], x[2] if len(x) > 2 else "")}</div></div>' for x in n[key]) + "</div>")
    w("</div><h3>機構觀點</h3>")
    w(table(["機構(日期)", "目標價", "關鍵假設"],
            [("hl", [("", "本頁錨點"), ("n", c + g(d["target"])), ("", f'{t(a["name"])} × {g(a["mid"])}x')])] +
            [("", [("", t(x[0])), ("n", t(x[1])), ("", t(x[2]))]) for x in n["inst"]]))
    if not us:
        w(f'<h3>三大法人籌碼流向(近 10 個交易日)</h3>\n<div class="instflow" data-code="{code}">{keep["instflow"]}</div>\n<!--/instflow-->')
        if n.get("etf"):
            w(f'<div class="note">{t(n["etf"])}</div>')
    w('<h2 id="s2">② 基本面與同業估值 — 現在貴不貴?</h2>')
    pr = n["peers"]
    w(table([H.escape(x) for x in pr["head"]],
            [("hl" if r[0].startswith(code) else "", [("n" if i else "", t(x)) for i, x in enumerate(r)]) for r in pr["rows"]]))
    w(f'<div class="note">{t(pr["note"])}</div>')
    w(f'<div class="flow"><b>估值判斷:{n["valuation"]}</b>。{t(n["valuation_text"])}'
      f'<br><b>現價隱含什麼:</b>若用 {g(a["mid"])}x 回推,{c}{g(p)} 等於市場只相信 {c}{g(round(d["implied"], 2))} 的 {t(a["name"])},'
      f'比本頁採用的 {c}{g(a["eps"])} {"低" if d["implied"] < a["eps"] else "高"} {abs(pct(d["implied"], a["eps"])):.0f}%。</div>')
    w("<h3>估值方法交叉檢核</h3>")
    rows = [("hl", [("", "★ " + t(a["name"]) + " × 倍數(採用)"), ("", t(a["src"])), ("n", f'{c}{g(d["lo"])}~{g(d["hi"])}(中值 {g(d["target"])})'),
                    (ret_cls(d["target"] - p), f'{"低" if p < d["target"] else "高"}於中值 {abs(pct(p, d["target"])):.1f}%')])]
    for m in n["methods"]:
        lo, hi = m["lo"], m["hi"]
        mid = m.get("mid", (lo + hi) / 2)
        rows.append(("", [("", t(m["name"])), ("", t(m["basis"])), ("n", f'{c}{g(round(lo, 1))}~{g(round(hi, 1))}(中值 {g(round(mid, 1))})'),
                          ("muted", f'{"低" if p < mid else "高"}於中值 {abs(pct(p, mid)):.1f}%;僅對照')]))
    w(table(["方法", "關鍵假設", "合理價區間", f"現價 {c}{g(p)} vs 中值"], rows))
    w('<div class="note">只採用一種高信度方法,不把不同方法的結果平均;其餘僅用來檢查是否互相矛盾。</div>')
    w('<h2 id="s3">③ 風險報酬 — 還有多少空間?</h2>')
    w("<h2>三年估值路徑</h2>".replace("<h2>", "<h3>").replace("</h2>", "</h3>"))
    prow = []
    for y in n["path"]:
        lo, hi = tick(y[1] * y[2], us), tick(y[1] * y[3], us)
        mid = (lo + hi) / 2
        cum = pct(mid, p)
        prow.append(("", [("n", t(y[0])), ("", f"{c}{g(y[1])}({t(y[4])})"), ("n", f"{g(y[2])}~{g(y[3])}x"), ("n", f"{c}{g(lo)}~{g(hi)}(中值 {g(round(mid, 2))})"),
                          (ret_cls(cum), f"約 {cum:+.1f}%")]))
    w(table(["年度", f"{metric}假設" if n["anchor"].get("metric") else "EPS 假設", "合理倍數", "對應價位區間", "現價買入隱含報酬(累積)"], prow))
    w("<h3>四種股價情境</h3>")
    w(ladder(n, d))
    w(table(["情境", "價位", "推導依據", "中值距<wbr>現價"],
            [("", [(s["cls"], s["label"].replace("(", "<wbr>(")), ("n", f'{c}{g(s["plo"])}~{g(s["phi"])}'), ("", f'{metric} {c}{g(s["eps"])} × {g(s["lo"])}~{g(s["hi"])}x;{t(s["why"])}'),
                   (ret_cls(s["ret"]), f'約 {s["ret"]:+.1f}%')]) for s in d["scn"]]))
    w('<h2 id="plan">交易計畫(左側/右側雙軌)</h2><div class="twocol">')
    w('<div class="card"><div class="label">左側計畫|逆勢分批</div>')
    if n["rating"] == "avoid":
        w(f'<div>目標價低於現價,<b>不規劃新的買進批次</b>。</div>')
    else:
        bs = batches(n, d)
        w(table(["批次", "價位", "倉位"], [("", [("", b[0]), ("green n", f"{g(b[1])}~{g(b[2])}"), ("", f"{b[3]}%(約 {m})")]) for b, m in zip(bs, batch_mults(bs, a["eps"]))]))
    w(f'<div class="note">硬停損:收盤跌破 <b class="red">{g(n["stop"])}</b>,距現價 {d["down"]:+.1f}%。{t(n["stop_why"])}</div></div>')
    R = n["right"]
    w(f'''<div class="card"><div class="label">右側計畫|止穩後順勢</div>
<div>觸發條件:收盤站上 <b class="green">{c}{g(R["trigger"])}</b>,且{t(R["cond"])}<br>
進場區:{c}{g(R["trigger"])}~{g(tick(R["trigger"] * 1.03, us))}<br>
假突破:觸發後兩日內收回 {c}{g(tick(R["trigger"] * .97, us))} 以下就出場<br>
移動停利:跌破 10 日線,或自高點回檔 10%</div></div></div>''')
    bull = d["scn"][2]
    if n["rating"] == "avoid":
        # 目標價在現價之下,「到目標價減碼」沒有意義,改寫成反彈出場
        w(f'''<div class="grid plangrid" style="margin-top:12px">
<div class="card"><div class="label">反彈減碼</div><div class="value amber">{c}{g(p)}~{g(R["trigger"])}</div><div class="note">已在目標價之上,未轉強前反彈先降低部位</div></div>
<div class="card"><div class="label">重新評估</div><div class="value amber">{c}{g(d["target"])} 以下</div><div class="note">跌到目標價以下,且虧損收斂,再重新分析</div></div>
</div>''')
    else:
        w(f'''<div class="grid plangrid" style="margin-top:12px">
<div class="card"><div class="label">第一次減碼</div><div class="value amber">{c}{g(d["target"])}~{g(max(d["hi"], d["target"]))}</div><div class="note">賣出 25~35%;到達目標價與 Base 區上緣</div></div>
<div class="card"><div class="label">第二次減碼</div><div class="value amber">{c}{g(bull["plo"])}~{g(bull["phi"])}</div><div class="note">再賣 25~35%;續抱條件是 Bull 情境的假設已兌現</div></div>
</div>''')
    w("<h3>下一批驗證點</h3><ul class=\"timeline\">" + "".join(
        f'<li><span class="date">{slash(v[0])}{"(約)" if v[2] else ""}</span>{t(v[1])}</li>' for v in n["verify"]) + "</ul>")
    w('<h2 id="sum">三句話總結</h2>')
    for i, (lab, key) in enumerate((("催化劑", "one1"), ("估值", "one2"), ("結論", "one3"))):
        pre = f"{rl}——" if key == "one3" else ""
        w(f'<div class="concl">{"①②③"[i]} <b>{lab}</b>:{pre}{t(n[key])}</div>')
    w("<footer>")
    w(f'股價基準:{slash(n["price_date"])} 收盤{"(美東)" if us else ""};製表 {slash(n["made"])}。頁面上方的「現價」每天盤後自動更新,其餘分析內容停在製表日。')
    if n.get("gaps"):
        w("<br><b>查無或未驗證:</b>" + t(";".join(n["gaps"])) + "。")
    w("<br>主要來源:<ul>" + "".join(f"<li>{src_link(x[0], x[1])}</li>" for x in n["sources"]) + "</ul>")
    w("四情境價位與交易計畫是依假設推導的框架,不是精確預測。<b>本分析僅供研究參考,非投資建議。投資有風險,決策請自行判斷。</b>\n</footer>\n</body>\n</html>\n")
    return "\n".join(o)


def to_meta(n, d):
    a, t = n["anchor"], Text(n, d)
    c = d["cur"]
    return {"name": n["index_name"], "market": n["market"], "file": n["file"], "analysis_date": n["price_date"],
            "analysis_price": n["price"], "tags": n["tags"], "target": d["target"], "stop": n["stop"],
            "basis": re.sub(r"\*\*", "", t.plain(
                f"{a['name']} {c}{g(a['eps'])} × {g(a['lo'])}~{g(a['hi'])}x = {c}{g(d['lo'])}~{g(d['hi'])},取 {g(a['mid'])}x = {c}{g(d['target'])}"
                f"(上檔 {d['up']:+.1f}%、停損 {d['down']:+.1f}%、報酬風險比 {t.v['rr']})。{a['why']} 停損:{n['stop_why']}")),
            "rating": n["rating"]}


def build_card(n, d, close):
    t = Text(n, d)
    code, us = n["code"], d["us"]
    rl, rc = RATE[n["rating"]]
    tk = f'{code}.{"US" if us else ("TWO" if n["market"] == "tpex" else "TW")}'
    m = to_meta(n, d)
    return f'''<a class="item" href="{n["file"]}" data-code="{code}" data-tags="{H.escape(" ".join(n["tags"]), quote=True)}" data-concl="{n["rating"]}"{' data-market="us"' if us else ""} data-review="{uf.review_state(m, close)[0]}">
  <div class="row1"><span class="name">{H.escape(n["index_name"])}<span class="tk">{tk}</span></span><span class="date">資料 {slash(n["price_date"])}|製表 {slash(n["made"])}</span></div>
  <div class="badges"><span class="badge purple">事件:{t(n["event_short"])}</span><span class="badge rate {rc}">評等:{rl}</span><span class="badge {VAL_CLS[n["valuation"]]}">估值:{n["valuation"]}</span><span class="badge {rc}">結論:{t(n["concl_short"])}</span><span class="autodispo" data-code="{code}"></span></div>
  <div class="oneliner">{t(n["oneliner"])}</div>
  <div class="verdict" data-code="{code}">{uf.build_verdict_html(m, close)}</div>
  <div class="fresh" data-code="{code}"></div>
</a>
'''


CARD_RE = r'<a class="item" href="{f}".*?</a>\n?'


def load_note(code):
    with open(os.path.join(NOTES, code + ".json"), encoding="utf-8") as f:
        return json.load(f)


def close_for(code, n, prices):
    """最新收盤;若現有價格早於本次基準日,就用基準價,避免新分析配到舊股價。"""
    pr = prices.get(code) or {}
    if pr.get("close") is not None and str(pr.get("date", "")) >= n["price_date"].replace("-", ""):
        return pr["close"]
    return n["price"]


def static_part(s):
    """去掉每日腳本會改寫的區塊,供 --check 比對。"""
    s = re.sub(r'(<div class="verdict"[^>]*>).*?(</div>)', r"\1\2", s, flags=re.S)
    s = re.sub(r'(<div class="instflow"[^>]*>).*?(</div>\n<!--/instflow-->)', r"\1\2", s, flags=re.S)
    s = re.sub(r'(<span class="autodispo"[^>]*>).*?(</span></h1>)', r"\1\2", s, flags=re.S)
    return re.sub(r'(<span class="dispostat"[^>]*>)[^<]*', r"\1", s)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("codes", nargs="*")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--copy", help="另存副本的資料夾")
    args = ap.parse_args()
    codes = args.codes or (sorted(f[:-5] for f in os.listdir(NOTES) if f.endswith(".json")) if args.all or args.check else [])
    if not codes:
        ap.error("請給代號,或用 --all / --check")
    prices = json.load(open(uf.PRICES_JSON, encoding="utf-8")).get("prices", {})
    notes = [(c, load_note(c)) for c in codes]
    built = []
    for code, n in notes:
        d = derive(n)
        path = os.path.join(BASE, n["file"])
        close = close_for(code, n, prices)
        built.append((code, n, d, path, close, build_page(n, d, close, existing_regions(path, code))))
    if args.check:
        bad = [c for c, n, d, path, _, page in built
               if not os.path.exists(path) or static_part(open(path, encoding="utf-8").read()) != static_part(page)]
        print(f"檢查 {len(built)} 份 note:" + (f"與頁面不一致 {bad}(請重建)" if bad else "全部與頁面一致"))
        sys.exit(1 if bad else 0)

    stocks = json.load(open(uf.STOCKS_JSON, encoding="utf-8"))
    cal = json.load(open(uf.CAL_JSON, encoding="utf-8"))
    idx = open(uf.INDEX, encoding="utf-8").read()
    cards = []
    for code, n, d, path, close, page in built:
        open(path, "w", encoding="utf-8").write(page)
        if args.copy:
            # 沿用資料夾裡既有的檔名,避免同一檔出現兩份
            old = [f for f in os.listdir(args.copy) if f.endswith(f"{code}_分析儀表板.html")]
            fn = old[0] if old else f"{n['name']}{code}_分析儀表板.html".replace("/", "")
            open(os.path.join(args.copy, fn), "w", encoding="utf-8").write(page)
        stocks[code] = to_meta(n, d)
        cal["events"] = [e for e in cal["events"] if e.get("code") != code] + [
            {"date": v[0], "code": code, "event": Text(n, d).plain(v[1]).replace("**", ""), "approx": bool(v[2])} for v in n["verify"]]
        pat = CARD_RE.format(f=re.escape(n["file"]))
        card = build_card(n, d, close)
        if args.codes:
            idx, k = re.subn(pat, "", idx, count=1, flags=re.S)
            cards.append(card)
        else:
            idx, k = re.subn(pat, lambda m: card, idx, count=1, flags=re.S)
            if not k:
                cards.append(card)
    if cards:
        first = idx.index('<a class="item"')
        idx = idx[:first] + "".join(cards) + idx[first:]
    cal["events"].sort(key=lambda e: (e["date"], e["code"]))
    open(uf.INDEX, "w", encoding="utf-8").write(idx)
    with open(uf.STOCKS_JSON, "w", encoding="utf-8") as f:
        json.dump(stocks, f, ensure_ascii=False, indent=2)
        f.write("\n")
    with open(uf.CAL_JSON, "w", encoding="utf-8") as f:
        json.dump(cal, f, ensure_ascii=False, indent=2)
        f.write("\n")
    for code, n, d, *_ in built:
        print(f"{code:5} {n['price']:g} → {d['target']:g} ({d['up']:+.1f}%) 停損 {n['stop']:g} ({d['down']:+.1f}%) RR {d['rr']:.1f} {RATE[n['rating']][0]} {n['file']}")


if __name__ == "__main__":
    main()
