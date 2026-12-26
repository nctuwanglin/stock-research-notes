"""Offline privacy checks. Never print matched text."""
import argparse
import html
from pathlib import Path
import re
import subprocess
import unicodedata

PERSON = r"(?:我(?!國|方)|本人|個人|自己|自家|家庭|家人|媽媽|爸爸|母親|父親|太太|先生|老婆|老公|配偶)"
DETAIL = r"(?:持股|持有|股數|張數|均價|成本|庫存|部位|帳戶|帳號|未實現損[益]|\d[\d,.]*(?:股|張))"
RULES = {
    "personal": PERSON + r"[^。，,;；!?]{0,10}" + DETAIL,
    "position": r"^持有(?:部位|[0-9,.]+張)|重分析持[股]|持股[:：]?\d+檔|持[倉]",
    "basis": r"買入成[本]|成本[價]|帳面損[益]",
    "trade": r"加碼[了]|已買[進]|買進[了]|賣出[了]|個人績[效]",
    "internal": r"portfolio[-_]dashboard|research[-_]queue",
    "account": r"(?:[帳賬][號戶]|account\b|acct\b|acct(?=\d))(?:代碼|號碼|ID)?[:=#-]?[A-Z_-]*\d[A-Z0-9_-]*|(?<![A-Z0-9])\d{4}-\d{7,8}(?!\d)",
}
PATTERNS = {k: re.compile(v, re.I) for k, v in RULES.items()}


COMMIT = re.compile(r"持股|持有|股數|張數|均價|庫存|部位", re.I)
# 提交訊息裡屬於公開市場資訊的講法,先拿掉再比對 COMMIT。
MARKET = re.compile(r"(?:ETF|法人|外資|陸資|投信|處分)(?:持股|持有)|持股(?:比率|水位)|持有期間", re.I)


def hits(line, *, message=False):
    line = unicodedata.normalize("NFKC", html.unescape(line))
    # Keep attributes and comments visible to the scanner too.
    raw = re.sub(r"[\s\u200b\ufeff]", "", line)
    visible = re.sub(r"<[^<>]*>", "", raw)
    found = set()
    for value in {raw, visible}:
        if message:
            if COMMIT.search(MARKET.sub("", value)):
                found.add("restricted")
            found.update(k for k, regex in PATTERNS.items() if regex.search(value))
            continue
        value = re.sub(r"(?<=/)(?:\d+\.)?個人績[效]儀表板(?=/)", "", value)
        value = re.sub(r"非個人持股建議|非個人部位|不構成任何個人持倉或操作建議", "", value)
        found.update(k for k, regex in PATTERNS.items() if regex.search(value))
    return sorted(found)


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL).decode("utf8", "replace")


def additions(span):
    patch = git("-c", "core.quotePath=false", "diff", "--no-ext-diff", "--no-renames",
                "--text", "-U0", span, "--")
    number = None
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            number = None
        elif number is None and line.startswith("+++ "):
            path = line[4:].rstrip("\t").removeprefix("b/")
        elif line.startswith("@@ "):
            number = int(line.split()[2][1:].split(",")[0])
        elif number is not None and line.startswith("+"):
            yield path, number, line[1:]
            number += 1


def lines(args):
    if args.commit_range:
        for sha in git("rev-list", args.commit_range, "--").splitlines():
            for n, line in enumerate(git("show", "-s", "--format=%B", sha).splitlines(), 1):
                yield "commit/" + sha, n, line, True
    if args.commit_msg_file:
        for n, line in enumerate(Path(args.commit_msg_file).read_text().splitlines(), 1):
            yield "commit", n, line, True
    if args.diff_range:
        for path, number, line in additions(args.diff_range):
            yield path, number, line, False
    if args.all:
        for name in git("ls-files", "-z").split("\0")[:-1]:
            content = git("show", ":" + name)
            for n, line in enumerate(content.split("\n"), 1):
                yield name, n, line, False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--commit-range")
    parser.add_argument("--commit-msg-file")
    parser.add_argument("--diff-range")
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args()
    if not any(vars(args).values()):
        parser.error("select a scan mode")
    failed = False
    try:
        if args.all or args.diff_range:
            for name in git("ls-files", "-z").split("\0")[:-1]:
                filename = Path(name).name.casefold()
                if filename.endswith(".json") and ("handoff" in filename or filename.startswith("research_" + "queue")):
                    print("index:0:private-input")
                    failed = True
        for path, number, line, message in lines(args):
            for rule in hits(line, message=message):
                print(f"{path}:{number}:{rule}")
                failed = True
    except (OSError, ValueError, subprocess.CalledProcessError):
        print("scan:0:input-error")
        return 2
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
