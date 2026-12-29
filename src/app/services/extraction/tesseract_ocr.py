import io

import pytesseract
from PIL import Image

from app.core.errors import ExtractionError


class TesseractOcr:
    """OCR local. Nécessite le programme Tesseract et ses données de langue
    (paquets `tesseract-ocr`, `tesseract-ocr-fra`, `tesseract-ocr-eng`)."""

    def __init__(self, languages: str = "fra+eng", command: str | None = None) -> None:
        self._languages = languages
        if command:
            pytesseract.pytesseract.tesseract_cmd = command

    def extract_text(self, image: bytes) -> str:
        try:
            with Image.open(io.BytesIO(image)) as img:
                return pytesseract.image_to_string(img, lang=self._languages, timeout=60).strip()
        except (
            pytesseract.TesseractError,
            pytesseract.TesseractNotFoundError,
            RuntimeError,
        ) as exc:
            raise ExtractionError("OCR indisponible ou en échec.") from exc
