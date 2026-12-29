from dataclasses import dataclass
from uuid import UUID

from app.models.locator import Locator
from app.models.segment import SegmentKind


@dataclass(frozen=True, slots=True)
class SearchHit:
    """Un passage retrouvé par la recherche hybride.

    rrf_score    : score de fusion (plus élevé = meilleur)
    dense_rank   : rang dans la recherche vectorielle (None si absent)
    sparse_rank  : rang dans la recherche plein texte (None si absent)
    rerank_score : score du cross-encoder (None si le reranker est désactivé)
    """

    chunk_id: int
    source: str
    space_id: int
    locator: Locator
    kind: SegmentKind
    content: str
    rrf_score: float
    dense_rank: int | None
    sparse_rank: int | None
    rerank_score: float | None = None
    document_id: UUID | None = None  # pour ouvrir le fichier cité (visualiseur)

    @property
    def best_score(self) -> float:
        return self.rerank_score if self.rerank_score is not None else self.rrf_score
