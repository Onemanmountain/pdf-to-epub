import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import pymupdf

from engine.v050.document import directory_lock, flatten, load_document


class DocumentTests(unittest.TestCase):
    def test_directory_lock_excludes_other_process_and_releases(self):
        script = """
import sys
from engine.v050.document import directory_lock
try:
    with directory_lock(sys.argv[1], '.job.lock'):
        print('acquired')
except OSError:
    print('blocked')
    raise SystemExit(23)
"""
        with tempfile.TemporaryDirectory() as tmp:
            def attempt():
                return subprocess.run([sys.executable, "-c", script, tmp],
                                      cwd=Path(__file__).resolve().parents[1],
                                      capture_output=True, text=True, timeout=10)
            with directory_lock(tmp, ".job.lock"):
                blocked = attempt()
                self.assertEqual(blocked.returncode, 23, blocked.stderr)
                self.assertEqual(blocked.stdout.strip(), "blocked")
            released = attempt()
            self.assertEqual(released.returncode, 0, released.stderr)
            self.assertEqual(released.stdout.strip(), "acquired")

    def test_directory_lock_does_not_chain_import_error_on_inner_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            caught = None
            try:
                with directory_lock(tmp, ".job.lock"):
                    raise RuntimeError("inner failure")
            except RuntimeError as exc:
                caught = exc
            self.assertIsNotNone(caught)
            self.assertIsNone(caught.__context__)

    def test_concurrent_ingest_cannot_start_another_mineru_process(self):
        script = '''
import sys
from engine.v050.document import ingest
try:
    ingest(sys.argv[1], sys.argv[2], executable='must-not-launch-mineru')
except (PermissionError, BlockingIOError):
    print('parse locked')
    raise SystemExit(23)
'''
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / 'source.pdf'
            pdf.write_bytes(b'lock-is-checked-before-parsing')
            with directory_lock(root / 'parser', '.parse.lock'):
                result = subprocess.run([sys.executable, '-B', '-c', script, str(pdf), str(root / 'parser')],
                                        cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                        text=True, timeout=10)
            self.assertEqual(result.returncode, 23, result.stderr)
            self.assertEqual(result.stdout.strip(), 'parse locked')

    def make(self, root, pages):
        extracted = root / "extracted"
        extracted.mkdir()
        (extracted / "markdown.md").write_text("原始正文", encoding="utf-8")
        (extracted / "middle_json.json").write_text(json.dumps({"pages": pages}), encoding="utf-8")
        with pymupdf.open() as pdf:
            pdf.new_page()
            pdf.new_page()
            pdf.save(root / "book.pdf")

    def test_inline_nested_rows_and_image_are_preserved(self):
        self.assertEqual(flatten([{"content": "甲"}, {"content": "乙"}]), "甲乙")
        self.assertEqual(flatten([{"content": "甲"}, {"content": "乙"}], rows=True), "甲\n乙")
        self.assertEqual(flatten({"type": "image_body", "image_path": "images/a.png"}), "![](images/a.png)")

    def test_input_assets_and_original_pdf_invalidate_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make(root, [{"page_idx": 0, "blocks": [{"type": "text", "bbox": [.1,.1,.9,.9], "content": "原始正文"}]}])
            first = load_document(root)
            self.assertEqual(first["blocks"][0]["text"], "原始正文")
            self.assertIn({"kind": "empty_parser_page", "page": 1}, first["warnings"])
            images = root / "extracted/images"
            images.mkdir()
            (images / "a.png").write_bytes(b"original")
            self.assertNotEqual(first["input_digest"], load_document(root)["input_digest"])
            self.assertEqual(first["blocks"][0]["source_id"], load_document(root)["blocks"][0]["source_id"])

    def test_top_level_image_and_table_payloads_are_not_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make(root, [{'page_idx': 0, 'blocks': [
                {'type': 'image', 'image_path': 'images/a.png', 'content': []},
                {'type': 'table', 'html': '<table><tr><td>A</td></tr></table>'},
                {'type': 'table', 'content': [], 'html': '<table><tr><td>B</td></tr></table>'},
                {'type': 'text', 'content': [], 'text': 'fallback text'},
            ]}])
            blocks = load_document(root)['blocks']
            self.assertEqual(blocks[0]['text'], '![](images/a.png)')
            self.assertIn('<table>', blocks[1]['text'])
            self.assertIn('<td>B</td>', blocks[2]['text'])
            self.assertEqual(blocks[3]['text'], 'fallback text')

    def test_duplicate_and_out_of_range_pages_rejected(self):
        for pages in ([{"page_idx": 0}, {"page_idx": 0}], [{"page_idx": 2}]):
            with self.subTest(pages=pages), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.make(root, pages)
                with self.assertRaisesRegex(ValueError, "page index"):
                    load_document(root)

    def test_unknown_parser_shape_does_not_silently_produce_empty_book(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make(root, [])
            (root / "extracted/middle_json.json").write_text('{"pdf_info": []}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unsupported MinerU schema"):
                load_document(root)

    def test_unsupported_content_field_cannot_be_silently_treated_as_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make(root, [{'page_idx': 0, 'blocks': [
                {'type': 'text', 'children': [{'text': 'must not vanish'}]},
            ]}])
            with self.assertRaisesRegex(ValueError, 'unsupported MinerU content object'):
                load_document(root)


if __name__ == "__main__":
    unittest.main()
