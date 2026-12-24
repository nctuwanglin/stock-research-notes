#!/usr/bin/env python3
"""
發佈前一致性驗證器 — 擋住「同一個數字散落多處、彼此不一致」這類錯誤。

背景:停損價手工維護在 3 個地方(verdictbox vstop / 交易計畫硬停損 / stocks.json.stop),
分析基準價手工維護在 4 個地方(現價卡 / 交叉檢核表頭 / 情境圖▲ / stocks.json.analysis_price),
過去沒有任何交叉校驗,導致同一頁出現兩個出場價、買進階梯整段落在停損之下等問題。

用法:
    python3 scripts/validate_dashboards.py              # 報告模式,永遠 exit 0
    python3 scripts/validate_dashboards.py --strict     # 有 ERROR 就 exit 1(CI 用)
    python3 scripts/validate_dashboards.py --file 2330-tsmc.html
    python3 scripts/validate_dashboards.py --json       # 機器可讀
"""
import argparse, glob, json, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from update_freshness import RATING_LABEL, apply_split, scale_suspect  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LADDER_TOL = 1.5      # 情境圖座標容差(百分點)
PCT_TOL    = 1.0      # 百分比重算容差(百分點)


def num(s):
    """'2,470.5' / '$140' / '1950' -> float"""
    if s is None:
        return None
    s = str(s).replace(',', '').replace('$', '').strip()
    m = re.search(r'-?\d+(?:\.\d+)?', s)
    return float(m.group()) if m else None


def load_json(path, default=None):
    try:
        with open(os.path.join(ROOT, path), encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default if default is not None else {}


# ---------------- 抽取器:把散落各處的同一個數字撈出來 ----------------

def extract(html):
    d = {}

    m = re.search(r'<span class="vstop">\s*([^<]+?)\s*</span>', html)
    d['vstop'] = num(m.group(1)) if m else None

    m = re.search(r'硬停損[^<]*?<b class="red">\s*([^<]+?)\s*</b>', html)
    d['plan_stop'] = num(m.group(1)) if m else None

    m = re.search(r'現價[^<]{0,30}</div>\s*<div class="value[^"]*">\s*([^<]+?)\s*</div>', html)
    d['card_price'] = num(m.group(1)) if m else None

    m = re.search(r'<th>\s*現價\s*([\d,\.\$]+)\s*vs', html)
    d['table_price'] = num(m.group(1)) if m else None

    m = re.search(r'<div class="mark below"[^>]*>.*?<div class="price">\s*([^<]+?)\s*</div>', html, re.S)
    d['ladder_price'] = num(m.group(1)) if m else None

    m = re.search(r'<div class="mark below"[^>]*style="left:\s*([\d.]+)%', html)
    d['ladder_price_left'] = float(m.group(1)) if m else None

    m = re.search(r'刻度\s*([\d,\.]+)\s*[~～]\s*([\d,\.]+)', html)
    d['scale'] = (num(m.group(1)), num(m.group(2))) if m else None

    # 左側計畫三批:第一批 / 第二批 / 第三批
    batches = []
    for label in ('第一批', '第二批', '第三批'):
        mb = re.search(rf'<td>\s*{label}\s*</td>\s*<td[^>]*>\s*([\d,\.\$]+)\s*[~～\-–]\s*([\d,\.\$]+)\s*</td>', html)
        if mb:
            batches.append((label, num(mb.group(1)), num(mb.group(2))))
    d['batches'] = batches

    # 四情境標記(不含現價▲)
    marks = []
    for m in re.finditer(
            r'<div class="mark(?: hi)?"[^>]*style="left:\s*([\d.]+)%"[^>]*>(.*?)(?=<div class="mark|</div>\s*<table|\Z)',
            html, re.S):
        left, blk = float(m.group(1)), m.group(2)
        pm = re.search(r'<div class="price[^"]*"[^>]*>\s*([^<]+?)\s*</div>', blk)
        lm = re.search(r'<div class="lbl">\s*([^<]+?)\s*</div>', blk)
        if not pm:
            continue
        nums = [num(x) for x in re.findall(r'[\d,]+(?:\.\d+)?', pm.group(1))]
        nums = [n for n in nums if n is not None]
        if not nums:
            continue
        marks.append({'left': left, 'label': (lm.group(1) if lm else '?'),
                      'text': pm.group(1), 'mid': sum(nums) / len(nums)})
    d['marks'] = marks
    return d


# ---------------- 檢查規則 ----------------

def check_file(fname, html, meta, close, shown=None):
    """回傳 [(level, rule, message), ...]"""
    out = []
    E = lambda r, m: out.append(('ERROR', r, m))
    W = lambda r, m: out.append(('WARN', r, m))

    d = extract(html)
    js_stop   = num(meta.get('stop'))
    js_target = num(meta.get('target'))
    js_price  = num(meta.get('analysis_price'))
    rating    = meta.get('rating')

    # R1 停損三處一致
    stops = {'verdictbox': d['vstop'], '交易計畫': d['plan_stop'], 'stocks.json': js_stop}
    present = {k: v for k, v in stops.items() if v is not None}
    if len(set(present.values())) > 1:
        E('R1-停損不一致', '停損價三處不同:' + '、'.join(f'{k}={v:g}' for k, v in present.items()))

    # R2 基準價四處一致
    prices = {'現價卡': d['card_price'], '交叉檢核表頭': d['table_price'],
              '情境圖': d['ladder_price'], 'stocks.json': js_price}
    present = {k: v for k, v in prices.items() if v is not None}
    if len(set(present.values())) > 1:
        E('R2-基準價不一致', '分析基準價多處不同:' + '、'.join(f'{k}={v:g}' for k, v in present.items()))

    # R3 交易計畫邏輯:批次不得低於停損、須嚴格遞減不重疊
    stop = d['plan_stop'] if d['plan_stop'] is not None else js_stop
    if stop is not None and d['batches']:
        below = [b for b in d['batches'] if b[1] < stop]
        if below:
            allb = len(below) == len(d['batches'])
            msg = '、'.join(f'{b[0]} {b[1]:g}~{b[2]:g}' for b in below)
            if allb:
                # 若該頁已明確標註「左側計畫暫停適用」,代表是已知且已對讀者揭露的狀態,降為 WARN
                lvl = W if '左側計畫暫停適用' in html else E
                lvl('R3-批次全低於停損', f'全部 {len(below)} 批都在硬停損 {stop:g} 之下,整份左側計畫無法執行:{msg}')
            else:
                E('R3-批次低於停損', f'批次下限低於硬停損 {stop:g}(該區間永遠不會成交):{msg}')
    for i in range(len(d['batches']) - 1):
        (l1, lo1, hi1), (l2, lo2, hi2) = d['batches'][i], d['batches'][i + 1]
        if hi2 >= lo1:
            E('R3-批次重疊', f'{l1} {lo1:g}~{hi1:g} 與 {l2} {lo2:g}~{hi2:g} 重疊或順序反轉')

    # R4 停損 vs 最新收盤
    if stop is not None and close is not None and stop >= close:
        # 這是市場狀態而非撰寫錯誤,且 update_freshness.py 已自動在頁面注入「停損已觸發」提示,
        # 故列為 WARN——它代表「該頁需要重新分析」,不該讓每日 CI 因股價下跌而轉紅。
        W('R4-停損已觸發', f'硬停損 {stop:g} ≥ 最新收盤 {close:g},該頁需重新分析'
                        + (f';評等仍為 {rating}' if rating == 'buy' else ''))

    # R5 評等門檻(對應目標價校準規則:偏多≥+10%、觀望≤-10%)
    if js_target and js_price:
        up = (js_target / js_price - 1) * 100
        if rating == 'buy' and up < 10:
            E('R5-評等門檻', f'評等 buy 但上檔僅 {up:+.1f}%(需 ≥+10%)')
        elif rating == 'avoid' and up > -10:
            E('R5-評等門檻', f'評等 avoid 但上檔為 {up:+.1f}%(需 ≤-10%)')
        elif rating == 'hold' and not (-10 <= up <= 15):
            W('R5-評等門檻', f'評等 hold 但上檔為 {up:+.1f}%(中性帶為 -10%~+15%)')

    # R6 「折價」用詞須用 (1 - 現價/目標),不可填上漲空間
    if js_target and js_price:
        up   = (js_target / js_price - 1) * 100
        disc = (1 - js_price / js_target) * 100
        for m in re.finditer(r'折價\s*([\d.]+)\s*%', html):
            v = float(m.group(1))
            if abs(v - up) < PCT_TOL and abs(v - disc) > PCT_TOL:
                E('R6-折價用詞', f'寫「折價 {v}%」但該數字其實是上漲空間;真折價為 {disc:.1f}%')
                break

    # R7 情境圖座標須與刻度公式相符
    if d['scale']:
        lo, hi = d['scale']
        if hi and lo is not None and hi != lo:
            allm = list(d['marks'])
            if d['ladder_price'] is not None and d['ladder_price_left'] is not None:
                allm.append({'left': d['ladder_price_left'], 'label': '現價▲',
                             'text': f"{d['ladder_price']:g}", 'mid': d['ladder_price']})
            for mk in allm:
                exp = 4 + (mk['mid'] - lo) / (hi - lo) * 92
                if abs(mk['left'] - exp) > LADDER_TOL:
                    lvl = E if mk['label'] == '現價▲' else W
                    lvl('R7-情境圖座標',
                        f"{mk['label']}({mk['text']}) 位置 {mk['left']}% 應為 {exp:.1f}%(差 {mk['left']-exp:+.1f}pp)")

    # R10 三年估值路徑的報酬欄:全站統一用「累積報酬」(中值/分析基準價 − 1)。
    #     原本表頭寫「年化」但 73/84 列填的其實是累積,且多數列的持有期間根本沒定義。
    if js_price:
        sec = re.search(r'<h[23]>三年估值路徑</h[23]>\s*(?:<div class="tw[^"]*">)?<table>(.*?)</table>', html, re.S)
        if sec:
            for row in re.findall(r'<tr>(.*?)</tr>', sec.group(1), re.S)[1:]:
                tds = re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)
                if len(tds) < 5: continue
                rng, ret = re.sub(r'<[^>]*>', '', tds[3]), re.sub(r'<[^>]*>', '', tds[4])
                rm = re.search(r'中值\s*約?\s*([\d,\.]+)', rng)
                pm = re.search(r'([-+]?\d+(?:\.\d+)?)\s*%', ret)
                if not (rm and pm): continue
                cum = (num(rm.group(1)) / js_price - 1) * 100
                if abs(float(pm.group(1)) - cum) > 2:
                    E('R10-路徑表報酬', f'該列寫 {pm.group(1)}%,但中值 {rm.group(1)} 對基準價 '
                                    f'{js_price:g} 的累積報酬為 {cum:+.0f}%')

    # R9 標籤平衡:自動填充腳本的取代式多為非貪婪,注入內容若含 </div> 會讓收尾標籤變孤兒,
    #    而且每跑一次多一個,靜默累積。這條規則專門盯這種「重跑才會壞」的問題。
    for tag in ('div', 'table', 'tr', 'span', 'style'):
        o, c2 = html.count(f'<{tag}'), html.count(f'</{tag}>')
        if o != c2:
            E('R9-標籤不平衡', f'<{tag}> {o} 個 vs </{tag}> {c2} 個(相差 {o-c2:+d})')

    # R11 價位量級:現價與基準價差到 0.35 倍以下或 3 倍以上,多半是分割/減資沒換算
    if scale_suspect(shown or meta, close):
        W('R11-價位量級', f'基準價 {js_price:g} 對最新收盤 {close:g},可能有股票分割或減資,需換算後重新分析')

    # R12 頁內評等與登錄檔一致(取 .vrate 開頭;舊頁有「中性偏多」這類附註,只比對字首)
    m = re.search(r'<span class="vrate[^"]*">\s*([^<]+?)\s*</span>', html)
    if m and rating in RATING_LABEL and not m.group(1).startswith(RATING_LABEL[rating][0]):
        E('R12-評等不一致', f'頁內評等「{m.group(1)}」,stocks.json 為 {rating}({RATING_LABEL[rating][0]})')

    out += check_markup(html)
    return out + check_placeholders(html)


# 只給腳本定位用、本來就不需要樣式的 class
HOOK_CLASSES = {'autodispo', 'dispostat', 'calpanel'}


def check_markup(html):
    """R13 用了沒定義的 class / CSS 變數(靜默失效,看起來像版面怪怪的卻沒有錯誤訊息)。"""
    css = ' '.join(re.findall(r'<style>(.*?)</style>', html, re.S))
    body = re.sub(r'<(style|script)>.*?</\1>|<!--.*?-->', '', html, flags=re.S)
    known = set(re.findall(r'\.([A-Za-z_][\w-]*)', css)) | HOOK_CLASSES
    used = {c for v in re.findall(r'class="([^"]*)"', body) for c in v.split()}
    out = []
    if used - known:
        out.append(('ERROR', 'R13-未定義樣式', '用了沒定義的 class:' + '、'.join(sorted(used - known))))
    miss = set(re.findall(r'var\((--[\w-]+)', html)) - set(re.findall(r'(--[\w-]+)\s*:', css))
    if miss:
        out.append(('ERROR', 'R13-未定義樣式', '用了沒定義的 CSS 變數:' + '、'.join(sorted(miss))))
    return out


PRIVATE = re.compile(r'持股成本|平均成本|均價成本|我的持股|本人持有|證券帳[戶號]')
EMAIL = re.compile(r'[\w.+-]+@[\w-]+\.[\w.]+')


def check_private(name, text):
    """R14 公開網站不得出現個人持股、帳戶或信箱。"""
    hits = sorted(set(PRIVATE.findall(text)) | {'電子信箱' for m in EMAIL.findall(text) if 'noreply' not in m})
    return [('ERROR', 'R14-個資', f'{name} 出現 ' + '、'.join(hits))] if hits else []


def check_index(index, stocks, exists):
    """R15 首頁卡片 ↔ stocks.json ↔ 檔案 三方一致。exists(檔名) -> bool"""
    out = []
    E = lambda m: out.append(('ERROR', 'R15-首頁不一致', m))
    cards = {}
    for m in re.finditer(r'<a class="item"([^>]*)>(.*?)</a>', index, re.S):
        a = dict(re.findall(r'([\w-]+)="([^"]*)"', m.group(1)))
        code = a.get('data-code')
        if code in cards:
            E(f'{code} 有兩張卡片')
        cards[code] = (a, m.group(2))
    for code in sorted(set(stocks) - set(cards)):
        E(f'{code} 已登錄但首頁沒有卡片')
    for code, (a, body) in cards.items():
        v = stocks.get(code)
        if not v:
            E(f'{code} 有卡片但 stocks.json 沒登錄')
            continue
        if a.get('href') != v['file']:
            E(f"{code} 連結 {a.get('href')} 與登錄檔 {v['file']} 不同")
        if not exists(a.get('href', '')):
            E(f"{code} 連結的檔案 {a.get('href')} 不存在")
        if a.get('data-concl') != v['rating']:
            E(f"{code} data-concl={a.get('data-concl')} 與評等 {v['rating']} 不同")
        if (a.get('data-market') == 'us') != (v['market'] == 'us'):
            E(f'{code} data-market 與登錄檔市場不同')
        m = re.search(r'評等:\s*([^<(]+)', body)
        lab = RATING_LABEL[v['rating']][0]
        if m and not m.group(1).strip().startswith(lab):
            E(f'{code} 卡片評等「{m.group(1).strip()}」,登錄檔為 {lab}')
        m = re.search(r'資料 (\d{4}/\d{2}/\d{2})', body)
        if m and m.group(1) != v['analysis_date'].replace('-', '/'):
            out.append(('WARN', 'R15-首頁不一致', f"{code} 卡片資料日 {m.group(1)},登錄檔為 {v['analysis_date']}"))
    return out


def check_calendar(events, stocks):
    out = []
    for e in events:
        if e.get('code') not in stocks:
            out.append(('ERROR', 'R16-日曆', f"{e.get('code')} 不在 stocks.json"))
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', e.get('date', '')):
            out.append(('ERROR', 'R16-日曆', f"{e.get('code')} 日期格式錯誤:{e.get('date')}"))
    return out


def check_placeholders(html):
    out = []
    E = lambda r, m: out.append(('ERROR', r, m))
    # R8 佔位符不得殘留
    for ph in ('目標價載入中', '籌碼資料更新中', '現價更新中'):
        if ph in html:
            E('R8-佔位符殘留', f'發佈版仍含未填充的佔位符「{ph}」')
    if re.search(r'<span class="dispostat" data-code="[^"]+"></span>', html):
        E('R8-佔位符殘留', '`.dispostat` 為空(處置/注意股狀態未填)')

    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--strict', action='store_true', help='有 ERROR 就 exit 1(CI 用)')
    ap.add_argument('--file', help='只檢查單一檔案')
    ap.add_argument('--json', action='store_true', help='輸出 JSON')
    args = ap.parse_args()

    stocks = {k: v for k, v in load_json('data/stocks.json').items() if isinstance(v, dict)}
    by_file = {v['file']: (k, v) for k, v in stocks.items() if 'file' in v}
    praw = load_json('data/prices.json')
    pmap = praw.get('prices', praw) if isinstance(praw, dict) else {}

    files = [args.file] if args.file else sorted(
        os.path.basename(f) for f in glob.glob(os.path.join(ROOT, '*.html'))
        if os.path.basename(f) != 'index.html')

    report, n_err, n_warn = {}, 0, 0
    for fname in files:
        path = os.path.join(ROOT, fname)
        if not os.path.exists(path):
            print(f'找不到檔案:{fname}', file=sys.stderr)
            continue
        code, meta = by_file.get(fname, (None, {}))
        pe = pmap.get(code) if code else None
        close = num(pe.get('close')) if isinstance(pe, dict) else None
        with open(path, encoding='utf-8') as f:
            html = f.read()
        # 已知有分割時,用換算後的價位比對(與頁面顯示同一口徑)
        shown = apply_split(meta, pe.get('split_factor')) if isinstance(pe, dict) else meta
        issues = check_file(fname, html, meta, close, shown) + check_private(fname, html)
        if issues:
            report[fname] = issues
            n_err += sum(1 for i in issues if i[0] == 'ERROR')
            n_warn += sum(1 for i in issues if i[0] == 'WARN')

    # 跨檔檢查:首頁、日曆、note 資料檔
    if not args.file:
        index = open(os.path.join(ROOT, 'index.html'), encoding='utf-8').read()
        site = {'index.html': check_index(index, stocks, lambda f: os.path.exists(os.path.join(ROOT, f)))
                + check_markup(index) + check_private('index.html', index),
                'data/calendar.json': check_calendar(load_json('data/calendar.json').get('events', []), stocks)}
        extra = [f for f in files if f not in by_file]
        if extra:
            site['index.html'].append(('ERROR', 'R15-首頁不一致', '有頁面沒登錄在 stocks.json:' + '、'.join(extra)))
        for p in glob.glob(os.path.join(ROOT, 'data', '**', '*.json'), recursive=True):
            rel = os.path.relpath(p, ROOT)
            site[rel] = site.get(rel, []) + check_private(rel, open(p, encoding='utf-8').read())
        for k, v in site.items():
            if v:
                report[k] = v
                n_err += sum(1 for i in v if i[0] == 'ERROR')
                n_warn += sum(1 for i in v if i[0] == 'WARN')

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for fname, issues in report.items():
            code, _ = by_file.get(fname, (None, {}))
            print(f'\n── {fname}  [{code}]')
            for lvl, rule, msg in issues:
                print(f'   {"✗" if lvl=="ERROR" else "!"} {lvl:5} {rule:18} {msg}')
        clean = len(files) - sum(1 for f in report if f in files)
        print(f'\n{"="*74}')
        print(f'檢查 {len(files)} 份:乾淨 {clean}、有問題 {len(files) - clean}  |  ERROR {n_err}、WARN {n_warn}')
        by_rule = {}
        for issues in report.values():
            for lvl, rule, _ in issues:
                by_rule.setdefault(rule, [0, 0])[0 if lvl == 'ERROR' else 1] += 1
        if by_rule:
            print(f'{"="*74}\n按規則統計:')
            for rule, (e, w) in sorted(by_rule.items(), key=lambda x: -(x[1][0] + x[1][1])):
                print(f'   {rule:22} ERROR {e:3}  WARN {w:3}')

    sys.exit(1 if (args.strict and n_err) else 0)


if __name__ == '__main__':
    main()
