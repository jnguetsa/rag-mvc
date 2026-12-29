import asyncio
import logging
import threading

import pymupdf

from app.core.errors import ExtractionError
from app.models.locator import Locator
from app.models.media_type import MediaType
from app.models.segment import ExtractedSegment, SegmentKind
from app.services.interfaces import OcrEngine

logger = logging.getLogger(__name__)

# PyMuPDF n'est PAS sûr en multithread (contexte MuPDF global), même sur des documents
# différents : deux `asyncio.to_thread` simultanés peuvent faire planter le processus.
# On sérialise donc tous les accès. Pour paralléliser, utilisez plusieurs processus
# (plusieurs workers d'ingestion), pas plusieurs threads.
_PYMUPDF_LOCK = threading.Lock()


class PdfLoader:
    """Un segment par page. Les blocs de texte sont séparés par un saut de ligne
    (comme dans votre charger_pdf actuel). Si une page n'a (presque) pas de texte
    et qu'un moteur OCR est fourni, la page est lue par OCR (PDF scanné)."""

    media_type = MediaType.PDF

    def __init__(
        self,
        ocr: OcrEngine | None = None,
        *,
        ocr_min_chars: int = 20,
        ocr_dpi: int = 200,
        max_ocr_pages: int = 200,
    ) -> None:
        self._ocr = ocr
        self._ocr_min_chars = ocr_min_chars
        self._ocr_dpi = ocr_dpi
        self._max_ocr_pages = max_ocr_pages

    async def load(self, content: bytes, filename: str) -> list[ExtractedSegment]:
        return await asyncio.to_thread(self._load_sync, content)

    def _load_sync(self, content: bytes) -> list[ExtractedSegment]:
        with _PYMUPDF_LOCK:
            return self._extract(content)

    def _extract(self, content: bytes) -> list[ExtractedSegment]:
        try:
            document = pymupdf.open(stream=content, filetype="pdf")
        except Exception as exc:
            raise ExtractionError("PDF illisible ou corrompu.") from exc

        segments: list[ExtractedSegment] = []
        ocr_pages = 0
        with document:
            if document.needs_pass:
                raise ExtractionError("PDF protégé par un mot de passe.")
            for index, page in enumerate(document):
                blocks = page.get_text("blocks", sort=True)
                text = "\n".join(b[4].strip() for b in blocks if b[6] == 0 and b[4].strip())
                kind = SegmentKind.TEXT
                if len(text) < self._ocr_min_chars and self._ocr is not None:
                    if ocr_pages >= self._max_ocr_pages:
                        continue  # plafond : un PDF de 2000 pages scannées bloquerait le worker
                    ocr_pages += 1
                    png = page.get_pixmap(dpi=self._ocr_dpi).tobytes("png")
                    try:
                        text = self._ocr.extract_text(png)
                        kind = SegmentKind.OCR
                    except ExtractionError:
                        # Une page illisible ne doit pas faire échouer tout le document.
                        logger.warning("OCR en échec sur la page %s", index + 1)
                if text.strip():
                    segments.append(ExtractedSegment(text, Locator(page=index + 1), kind))
        return segments
