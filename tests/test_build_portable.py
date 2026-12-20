# -*- coding: utf-8 -*-
"""发布打包边界：只允许白名单运行时代码和公开手册进入便携包。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import build_portable as bp


class PortableWhitelistTests(unittest.TestCase):
    def test_copy_tree_includes_only_runtime_allowlist(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src, dst = root / "src", root / "dst"
            src.mkdir()
            allowed = [
                "zx/__init__.py", "zx/report_search_ui.py", "zx/assets/zx.ico",
                "zhixue_downloader.py", "zhixue_gui.py", "README.md", "LICENSE",
                "requirements.txt", "requirements-pdf.txt", "start-gui.bat",
                "start-cli.bat", "install-deps.bat", "诊断.bat",
            ]
            for rel in allowed:
                path = src / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("runtime", encoding="utf-8")
            private = [
                "sync-md/学情报告.md", "sync-json/report.json", "sync/a.md",
                "导出/数学/report.md", "JSON/report.json", "MD/report.md",
                "docs/bug20261218.pdf", "docs/学情报告-全量导出核对报告.md",
                "config/providers.json", "logs/gui.log", ".tmp/note.txt",
                "zhixue_config.json", "build_release.py", "sync-md/private.py",
                "zx/__pycache__/export.cpython-314.pyc", "zx/old.pyc",
            ]
            for rel in private:
                path = src / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("private", encoding="utf-8")

            bp.copy_tree(src, dst)

            actual = {p.relative_to(dst).as_posix() for p in dst.rglob("*") if p.is_file()}
            self.assertEqual(actual, set(allowed))
            self.assertNotIn("vendor", {p.name for p in dst.iterdir()})

    def test_release_sources_are_explicit_allowlists(self):
        self.assertEqual(bp.ROOT_DIRS, ("zx",))
        self.assertEqual(bp.PUBLIC_DOCS, ("产品使用手册.md", "产品使用手册.pdf"))
        for name in ("sync-md", "sync-json", "JSON", "MD", "导出", "config", "logs", ".tmp"):
            self.assertNotIn(name, bp.ROOT_DIRS)
        self.assertNotIn("zhixue_config.json", bp.ROOT_FILES)
        self.assertNotIn("build_release.py", bp.ROOT_FILES)


if __name__ == "__main__":
    unittest.main()
