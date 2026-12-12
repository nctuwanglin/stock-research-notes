#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
讓研究筆記不被搜尋引擎收錄:確保根目錄每個 .html 的 <head> 都有
<meta name="robots" content="noindex, nofollow">。

- 新增的個股頁不用手動加:push 時 .github/workflows/noindex.yml 會跑這支,
  每日盤後 update.yml 也會再跑一次當保險。
- 冪等:已有 name="robots" 的頁面不動。
- 刻意不用 robots.txt Disallow:專案站的 robots.txt 不在網域根目錄,搜尋引擎
  不會讀;而且封鎖爬取會讓搜尋引擎看不到 noindex,已收錄的頁面反而移不掉。

執行:python3 scripts/ensure_noindex.py        (就地修改,印出改了哪些檔)
      python3 scripts/ensure_noindex.py --check (只檢查,有缺就 exit 1)
"""
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
TAG = '<meta name="robots" content="noindex, nofollow">'
HAS_ROBOTS = re.compile(r'<meta\s+[^>]*name\s*=\s*["\']robots["\']', re.I)
CHARSET = re.compile(r'(<meta\s+charset\s*=[^>]*>[ \t]*\r?\n?)', re.I)
HEAD = re.compile(r'(<head(?:\s[^>]*)?>[ \t]*\r?\n?)', re.I)


def add_noindex(html):
    """回傳 (新內容, 是否有改)。優先插在 <meta charset> 後,其次 <head> 後。"""
    if HAS_ROBOTS.search(html):
        return html, False
    for pat in (CHARSET, HEAD):
        m = pat.search(html)
        if m:
            sep = "" if m.group(1).endswith("\n") else "\n"
            return html[:m.end()] + sep + TAG + "\n" + html[m.end():], True
    raise ValueError("找不到 <head>,無法加 noindex")


def main(argv):
    check = "--check" in argv
    missing = []
    for path in sorted(BASE.glob("*.html")):
        html = path.read_text(encoding="utf-8")
        new, changed = add_noindex(html)
        if not changed:
            continue
        missing.append(path.name)
        if not check:
            path.write_text(new, encoding="utf-8")
    verb = "缺少 noindex" if check else "已加上 noindex"
    for name in missing:
        print(f"{verb}: {name}")
    print(f"共 {len(missing)} 個檔案{verb}")
    return 1 if (check and missing) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
