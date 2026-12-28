import base64
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from document_ingestion import (
    DocumentInputError, decode_document, validate_document_batch,
    document_images, mark_duplicate_candidates,
)

class DocumentIngestionTests(unittest.TestCase):
    def test_accepts_real_jpeg_signature(self):
        raw = b"\xff\xd8\xff" + b"test-image-bytes"
        data = "data:image/jpeg;base64," + base64.b64encode(raw).decode()
        item = decode_document(data, "../private/receipt.jpg")
        self.assertEqual(item["mime"], "image/jpeg")
        self.assertEqual(item["filename"], "receipt.jpg")

    def test_rejects_spoofed_image_mime(self):
        raw = b"\xff\xd8\xfffake"
        data = "data:image/png;base64," + base64.b64encode(raw).decode()
        with self.assertRaises(DocumentInputError):
            decode_document(data, "fake.png")

    def test_rejects_invalid_base64_and_accepts_legacy_gif(self):
        with self.assertRaises(DocumentInputError):
            decode_document("data:image/jpeg;base64,%%%")
        gif = "data:image/gif;base64," + base64.b64encode(b"GIF89a" + b"fake-image-bytes").decode()
        self.assertEqual(decode_document(gif, "legacy.gif")["mime"], "image/gif")

    def test_rejects_pdf_without_pdf_magic(self):
        data = "data:application/pdf;base64," + base64.b64encode(b"not a pdf").decode()
        with self.assertRaises(DocumentInputError):
            decode_document(data, "statement.pdf")

    def test_batch_count_and_total_limits(self):
        raw = b"\xff\xd8\xff" + b"x"
        data = "data:image/jpeg;base64," + base64.b64encode(raw).decode()
        with self.assertRaises(DocumentInputError):
            validate_document_batch([])
        with self.assertRaises(DocumentInputError):
            validate_document_batch([{"filename": "x.jpg", "data": data}] * 11)

    def test_pdf_page_limit_and_rendering(self):
        try:
            import fitz
        except ImportError:
            self.skipTest("PyMuPDF is not installed in this test environment")
        pdf = fitz.open()
        for _ in range(9):
            pdf.new_page()
        raw = pdf.tobytes()
        pdf.close()
        data = "data:application/pdf;base64," + base64.b64encode(raw).decode()
        doc = decode_document(data, "statement.pdf")
        with self.assertRaises(DocumentInputError):
            document_images(doc)

    def test_single_page_pdf_renders_to_model_image(self):
        try:
            import fitz
        except ImportError:
            self.skipTest("PyMuPDF is not installed in this test environment")
        pdf = fitz.open()
        pdf.new_page()
        raw = pdf.tobytes()
        pdf.close()
        data = "data:application/pdf;base64," + base64.b64encode(raw).decode()
        parts, pages = document_images(decode_document(data, "one.pdf"))
        self.assertEqual(pages, 1)
        self.assertEqual(parts[0]["type"], "image_url")
        self.assertTrue(parts[0]["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_rejects_damaged_pdf_after_signature_check(self):
        data = "data:application/pdf;base64," + base64.b64encode(b"%PDF-1.7 broken").decode()
        with self.assertRaises(DocumentInputError):
            document_images(decode_document(data, "broken.pdf"))

    def test_duplicate_candidates_are_flagged_not_removed(self):
        base = {"date": "2026-12-28", "amount": 12.5, "merchant": "Cafe",
                "reason": "Coffee", "needs_review": False, "review_reason": ""}
        result = mark_duplicate_candidates([base, dict(base), {**base, "date": "2026-12-29"}])
        self.assertEqual(len(result), 3)
        self.assertFalse(result[0]["duplicate_candidate"])
        self.assertTrue(result[1]["duplicate_candidate"])
        self.assertEqual(result[1]["duplicate_of"], 0)
        self.assertTrue(result[1]["needs_review"])
        self.assertFalse(result[2]["duplicate_candidate"])

if __name__ == "__main__":
    unittest.main()
