"""导出后处理回归测试：公式规范化、图片去水印裁剪、JSON 与 Markdown 一致。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


class MathNormalizeTestCase(unittest.TestCase):
    def test_cross_line_formulas_are_not_merged(self):
        from zx.htmlmd import normalize_math

        text = "$F_1$\n$F_2$\n$F_3$"
        self.assertEqual(normalize_math(text), text)

    def test_long_adjacent_inline_formula_merges_cleanly(self):
        from zx.htmlmd import normalize_math

        left = "a" * 403
        right = "b" * 56
        source = f"${left}$ ${right}$"
        output = normalize_math(source)
        self.assertEqual(output, f"${left}{right}$")
        self.assertEqual(output.count("$"), 2)
        self.assertNotIn("$$", output)

    def test_display_math_block_is_kept(self):
        from zx.htmlmd import normalize_math

        display = "$$\nE=mc^2\n$$"
        text = f"{display}\n\n$F_1$\n$F_2$"
        output = normalize_math(text)
        self.assertIn(display, output)
        self.assertIn("$F_1$\n$F_2$", output)

    def test_inline_formula_is_not_promoted_to_block(self):
        from zx.htmlmd import promote_display_math

        text = "题干 $x^2$ 后面"
        self.assertEqual(promote_display_math(text), text)

    def test_latex_from_img_handles_encoded_and_short_formulas(self):
        from zx.htmlmd import html_to_markdown, latex_from_img

        self.assertEqual(latex_from_img({"data-latex": "{S_1}"}), "${S_1}$")
        self.assertEqual(latex_from_img({"data-latex": "%7BS_1%7D"}), "${S_1}$")
        self.assertEqual(latex_from_img({"data-latex": "F = ma"}), "$F = ma$")
        self.assertEqual(latex_from_img({"data-latex": "速度"}), "速度")
        rendered = html_to_markdown(
            '<p>速度 <img data-latex="{S_1}"> 与 <img data-latex="F = ma"></p>'
        )
        self.assertIn("${S_1}$", rendered)
        self.assertIn("$F = ma$", rendered)


class ImageCleanupTestCase(unittest.TestCase):
    def test_clean_transparent_removes_watermark_and_crops(self):
        try:
            from PIL import Image, ImageDraw
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"Pillow 不可用：{exc}")
        from zx.images import clean_transparent, pillow_available

        available, error = pillow_available()
        self.assertTrue(available, error)
        with TemporaryDirectory() as td:
            path = Path(td) / "sample.png"
            image = Image.new("RGBA", (100, 80), (0, 0, 0, 0))
            pixels = image.load()
            for y in range(80):
                for x in range(100):
                    pixels[x, y] = (150, 150, 150, 80)
            ImageDraw.Draw(image).rectangle((40, 30, 59, 49), fill=(20, 40, 200, 255))
            image.save(path)

            info = clean_transparent(path)
            self.assertIsNotNone(info)
            self.assertGreater(info["removed"], 0)
            self.assertLess(info["after"][0], info["before"][0])
            self.assertLess(info["after"][1], info["before"][1])
            with Image.open(path) as cleaned:
                self.assertEqual(cleaned.size, info["after"])


class ExportPaperJsonPostprocessTestCase(unittest.TestCase):
    def test_paper_json_matches_markdown_and_localizes_images(self):
        try:
            from PIL import Image
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"Pillow 不可用：{exc}")
        from zx.export import ExportOptions, export_paper

        image_url = "https://img.example/a.png"

        class FakeClient:
            def error_book(self, exam_id, paper_id):
                return [
                    {
                        "topicNumber": 1,
                        "score": 0,
                        "standardScore": 2,
                        "contentHtml": f'<p>题干 <img src="{image_url}"></p>',
                        "analysisHtml": "<p>解析 $x^2$</p>",
                    }
                ]

        class FakeDownloader:
            def __init__(self):
                self.failed = {}
                self.count = 0

            def download(self, urls, target_dir):
                target_dir.mkdir(parents=True, exist_ok=True)
                result = {}
                for index, url in enumerate(urls, 1):
                    path = target_dir / f"img{index}.png"
                    Image.new("RGBA", (8, 8), (0, 0, 0, 255)).save(path)
                    result[url] = path
                    self.count += 1
                return result

        with TemporaryDirectory() as td:
            folder = Path(td)
            options = ExportOptions(
                formats=("json", "md"),
                images=True,
                sheets=False,
                errorbooks=True,
            )
            meta, topics, images, md_text = export_paper(
                FakeClient(),
                {"examId": "e1", "examName": "测试考试"},
                {"paperId": "p1", "subjectName": "数学", "paperName": "数学卷"},
                folder,
                FakeDownloader(),
                options,
                lambda *_: None,
            )
            self.assertEqual(topics, 1)
            self.assertEqual(images, 1)
            payload = json.loads((folder / "paper.json").read_text(encoding="utf-8"))
            md_file = (folder / "paper.md").read_text(encoding="utf-8")
            self.assertEqual(payload["markdown"], md_file)
            dumped = json.dumps(payload, ensure_ascii=False)
            self.assertNotIn(image_url, dumped)
            self.assertIn("paper.assets/img1.png", dumped)
            self.assertNotIn("page-break", payload["markdown"])
            self.assertNotIn("ZX:LAND", payload["markdown"])
            self.assertTrue((folder / "paper.assets" / "img1.png").is_file())


if __name__ == "__main__":
    unittest.main()
