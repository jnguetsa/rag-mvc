from dataclasses import dataclass
from uuid import UUID

from app.models.locator import Locator
from app.models.segment import SegmentKind


@dataclass(frozen=True, slots=True)
class Chunk:
    """Un passage vectorisé. `space_id` est copié depuis le document (filtre rapide)."""

    document_id: UUID
    space_id: int
    index: int
    content: str
    locator: Locator
    kind: SegmentKind
    embedding: tuple[float, ...]
    id: int | None = None
