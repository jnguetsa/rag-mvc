import asyncio
import io
import logging

from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.errors import ExtractionError, LLMUnavailableError
from app.models.locator import Locator
from app.models.media_type import MediaType
from app.models.segment import ExtractedSegment, SegmentKind
from app.services.interfaces import ImageDescriber, OcrEngine

logger = logging.getLogger(__name__)

# Bombes de décompression (petit fichier, image géante en mémoire). ATTENTION : Pillow
# ne LÈVE DecompressionBombError qu'au-delà de 2 x MAX_IMAGE_PIXELS ; entre 1x et 2x il
# émet seulement un avertissement. D'où le contrôle explicite de la taille ci-dessous.
_MAX_PIXELS = 50_000_000
_MAX_SIDE = 2500


def _prepare_png(content: bytes) -> bytes:
    """Contrôle la taille AVANT de décoder les pixels, réduit, redresse (EXIF),
    convertit en RGB et ré-encode en PNG. Pour GIF/TIFF, seule la 1re image est lue."""
    try:
        with Image.open(io.BytesIO(content)) as img:  # ne lit que l'en-tête
            width, height = img.size
            if width * height > _MAX_PIXELS:
                raise ExtractionError("Image trop grande.")
            img.draft("RGB", (_MAX_SIDE, _MAX_SIDE))  # JPEG : décodage directement réduit
            img.thumbnail((_MAX_SIDE, _MAX_SIDE))  # réduire avant de convertir
            img = ImageOps.exif_transpose(img).convert("RGB")
            out = io.BytesIO()
            img.save(out, format="PNG")
            return out.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ExtractionError("Image illisible ou trop grande.") from exc


class ImageLoader:
    """Image -> texte indexable : OCR (texte visible) + description par un modèle de
    vision (contenu visuel : schémas, photos), si un `ImageDescriber` est fourni.
    Attention : la description envoie l'image à un service externe."""

    media_type = MediaType.IMAGE

    def __init__(self, ocr: OcrEngine, describer: ImageDescriber | None = None) -> None:
        self._ocr = ocr
        self._describer = describer

    async def load(self, content: bytes, filename: str) -> list[ExtractedSegment]:
        png = await asyncio.to_thread(_prepare_png, content)
        segments: list[ExtractedSegment] = []

        text = (await asyncio.to_thread(self._ocr.extract_text, png)).strip()
        if text:
            segments.append(
                ExtractedSegment(text, Locator(section="image - texte OCR"), SegmentKind.OCR)
            )
        if self._describer is not None:
            try:
                caption = (await self._describer.describe(png, "image/png")).strip()
            except LLMUnavailableError:
                # Sans OCR exploitable, l'échec est passager : le job sera réessayé.
                if not segments:
                    raise
                logger.warning("Description d'image indisponible, OCR seul conservé")
                caption = ""
            if caption:
                segments.append(
                    ExtractedSegment(
                        caption, Locator(section="image - description"), SegmentKind.CAPTION
                    )
                )
        return segments
