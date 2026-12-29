from dataclasses import dataclass
from uuid import UUID

from app.models.locator import Locator
from app.models.search import SearchHit


@dataclass(frozen=True, slots=True)
class Citation:
    source: str
    locator: Locator
    document_id: UUID | None = None
    space_id: int | None = None

    @property
    def label(self) -> str:
        return f"{self.source}, {self.locator.label()}"


@dataclass(frozen=True, slots=True)
class Answer:
    """Réponse du système. Si `refused` est vrai, aucune source n'est citée."""

    text: str
    refused: bool
    citations: tuple[Citation, ...] = ()
    hits: tuple[SearchHit, ...] = ()
