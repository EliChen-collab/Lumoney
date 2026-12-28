"""Safe, bounded in-memory ingestion helpers for Lumoney document extraction."""
from __future__ import annotations
import base64
import binascii
import re

MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_PDF_BYTES = 12 * 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_DOCUMENTS = 10
MAX_PDF_PAGES = 8
MAX_MODEL_IMAGES = 12
ALLOWED_IMAGE_MIMES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
DATA_URL_RE = re.compile(r"^data:(image/(?:jpeg|png|webp|gif)|application/pdf);base64,([A-Za-z0-9+/=]+)$")

class DocumentInputError(ValueError):
    pass

def _detect_image(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None

def decode_document(data_url: str, filename: str = "") -> dict:
    if not isinstance(data_url, str) or len(data_url) > MAX_TOTAL_BYTES * 2:
        raise DocumentInputError("Document payload is missing or too large.")
    match = DATA_URL_RE.fullmatch(data_url)
    if not match:
        raise DocumentInputError("Only genuine JPG, PNG, WEBP and PDF files are supported.")
    declared, encoded = match.groups()
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise DocumentInputError("Document data is not valid base64.") from None
    if not raw:
        raise DocumentInputError("The uploaded document is empty.")
    if declared == "application/pdf":
        if len(raw) > MAX_PDF_BYTES:
            raise DocumentInputError("Each PDF must be 12 MB or smaller.")
        if not raw.startswith(b"%PDF-"):
            raise DocumentInputError("The PDF signature is invalid; the file may be spoofed or damaged.")
        return {"filename": safe_filename(filename), "mime": declared, "bytes": raw}
    actual = _detect_image(raw)
    if actual != declared:
        raise DocumentInputError("The file signature does not match its declared image type.")
    if len(raw) > MAX_IMAGE_BYTES:
        raise DocumentInputError("Each image must be 12 MB or smaller.")
    return {"filename": safe_filename(filename), "mime": actual, "bytes": raw}

def safe_filename(value: str) -> str:
    name = str(value or "document").replace("\\", "/").split("/")[-1]
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name).strip(" .")[:120]
    return name or "document"

def document_images(document: dict) -> tuple[list[dict], int]:
    """Return model image_url parts and page count. PDF rendering is bounded and in-memory."""
    raw, mime = document["bytes"], document["mime"]
    if mime != "application/pdf":
        encoded = base64.b64encode(raw).decode("ascii")
        return [{"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}}], 1
    try:
        import fitz
    except ImportError:
        raise DocumentInputError("PDF processing is unavailable. Install project dependencies with: python3 -m pip install -r requirements.txt") from None
    try:
        pdf = fitz.open(stream=raw, filetype="pdf")
        if pdf.is_encrypted:
            raise DocumentInputError("Password-protected PDFs are not supported. Export an unlocked copy first.")
        count = pdf.page_count
        if count < 1 or count > MAX_PDF_PAGES:
            raise DocumentInputError(f"PDFs must contain between 1 and {MAX_PDF_PAGES} pages.")
        parts = []
        rendered_total = 0
        for page in pdf:
            rect = page.rect
            if rect.width <= 0 or rect.height <= 0 or rect.width * 1.5 > 10000 or rect.height * 1.5 > 10000 or rect.width * rect.height * 2.25 > 36000000:
                raise DocumentInputError("A PDF page is too large to render safely.")
            pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
            png = pix.tobytes("png")
            rendered_total += len(png)
            if len(png) > MAX_IMAGE_BYTES or rendered_total > MAX_TOTAL_BYTES:
                raise DocumentInputError("Rendered PDF pages exceed the safe processing limit.")
            encoded = base64.b64encode(png).decode("ascii")
            parts.append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + encoded}})
        pdf.close()
        return parts, count
    except DocumentInputError:
        raise
    except Exception:
        raise DocumentInputError("The PDF is damaged or could not be safely rendered.") from None

def validate_document_batch(items: list) -> list[dict]:
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_DOCUMENTS:
        raise DocumentInputError(f"Upload between 1 and {MAX_DOCUMENTS} documents at a time.")
    decoded = []
    total = 0
    for item in items:
        if not isinstance(item, dict):
            raise DocumentInputError("Each document must be an object.")
        doc = decode_document(item.get("data", ""), item.get("filename", ""))
        total += len(doc["bytes"])
        if total > MAX_TOTAL_BYTES:
            raise DocumentInputError("The combined upload size must not exceed 32 MB.")
        decoded.append(doc)
    return decoded

def mark_duplicate_candidates(transactions: list[dict]) -> list[dict]:
    """Flag exact same-date/amount/merchant candidates; never discard transactions."""
    seen = {}
    result = []
    for index, item in enumerate(transactions):
        merchant = re.sub(r"\s+", " ", str(item.get("merchant", "")).strip().casefold())
        amount = item.get("amount")
        key = (item.get("date"), round(float(amount), 2) if isinstance(amount, (int, float)) and not isinstance(amount, bool) else None, merchant)
        row = dict(item)
        if key[0] and key[1] is not None and merchant and key in seen:
            row["duplicate_candidate"] = True
            row["duplicate_of"] = seen[key]
            row["needs_review"] = True
            row["review_reason"] = (row.get("review_reason", "") + "; Possible duplicate of transaction " + str(seen[key] + 1)).strip("; ")
        else:
            row["duplicate_candidate"] = False
            if key[0] and key[1] is not None and merchant:
                seen[key] = index
        result.append(row)
    return result
