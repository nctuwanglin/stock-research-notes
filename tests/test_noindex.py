# -*- coding: utf-8 -*-
"""noindex 標記:要插在 <head> 內、可重複執行不重複插入。

執行:python3 -m unittest discover -s tests -q
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
from ensure_noindex import TAG, add_noindex  # noqa: E402

PAGE = ('<!DOCTYPE html>\n<html lang="zh-TW">\n<head>\n<meta charset="UTF-8">\n'
        '<title>t</title>\n</head>\n<body></body>\n</html>\n')


class NoindexTest(unittest.TestCase):
    def test_inserted_after_charset(self):
        out, changed = add_noindex(PAGE)
        self.assertTrue(changed)
        self.assertIn('<meta charset="UTF-8">\n' + TAG + "\n<title>", out)

    def test_idempotent(self):
        once, _ = add_noindex(PAGE)
        twice, changed = add_noindex(once)
        self.assertFalse(changed)
        self.assertEqual(once, twice)
        self.assertEqual(twice.count('name="robots"'), 1)

    def test_existing_robots_untouched(self):
        page = PAGE.replace("<title>", '<meta name="robots" content="noindex">\n<title>')
        out, changed = add_noindex(page)
        self.assertFalse(changed)
        self.assertEqual(out, page)

    def test_no_charset_uses_head(self):
        out, changed = add_noindex("<html><head><title>t</title></head></html>")
        self.assertTrue(changed)
        self.assertIn("<head>\n" + TAG + "\n<title>", out)

    def test_all_site_pages_have_noindex(self):
        base = Path(__file__).parent.parent
        missing = [p.name for p in base.glob("*.html")
                   if add_noindex(p.read_text(encoding="utf-8"))[1]]
        self.assertEqual(missing, [], f"這些頁面缺 noindex: {missing}")


if __name__ == "__main__":
    unittest.main()
