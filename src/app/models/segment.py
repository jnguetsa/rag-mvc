from dataclasses import dataclass, field
from enum import StrEnum

from app.models.locator import Locator


class SegmentKind(StrEnum):
    TEXT = "text"  # texte natif du document
    TABLE = "table"  # ligne(s) de tableau (Word, HTML)
    OCR = "ocr"  # texte reconnu dans une image / une page scannée
    CAPTION = "caption"  # description générée par un modèle de vision


@dataclass(frozen=True, slots=True)
class ExtractedSegment:
    """Texte produit par un loader, avec sa position et son origine."""

    text: str
    locator: Locator = field(default_factory=Locator)
    kind: SegmentKind = SegmentKind.TEXT
