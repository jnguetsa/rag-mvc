"""Service Recherche : question -> passages (recherche hybride puis reclassement)."""

from collections.abc import Collection
from uuid import UUID

from app.core.errors import InvalidInputError
from app.models.principal import Principal
from app.models.search import SearchHit
from app.services.interfaces import ChunkStore, Embedder, Reranker

MAX_QUESTION_LENGTH = 2000
MAX_TOP_K = 20


def validate_question(question: str) -> str:
    question = question.strip()
    if not question:
        raise InvalidInputError("La question est vide.")
    if len(question) > MAX_QUESTION_LENGTH:
        raise InvalidInputError(f"Question trop longue (maximum {MAX_QUESTION_LENGTH} caractères).")
    return question


class SearchService:
    """`min_rerank_score` : seuil sous lequel un passage est jugé hors sujet. Sans seuil,
    le système renvoie TOUJOURS `top_k` passages, même pour une question hors corpus,
    et tout repose sur la discipline du LLM. Calibrez-le avec scripts/run_evaluation.py
    (comparer `min_score_in_doc` et `max_score_out_doc`)."""

    def __init__(
        self,
        embedder: Embedder,
        chunks: ChunkStore,
        reranker: Reranker | None,
        *,
        retrieve_k: int = 20,
        top_k: int = 5,
        min_rerank_score: float | None = None,
    ) -> None:
        self._embedder = embedder
        self._chunks = chunks
        self._reranker = reranker
        self._retrieve_k = retrieve_k
        self._top_k = top_k
        self._min_score = min_rerank_score

    async def search(
        self,
        principal: Principal,
        question: str,
        *,
        top_k: int | None = None,
        space_ids: Collection[int] | None = None,
        document_id: UUID | None = None,
    ) -> list[SearchHit]:
        question = validate_question(question)
        # Les espaces viennent de SJDOC ; le client peut seulement les RESTREINDRE.
        return await self.retrieve(
            question, principal.readable_spaces(space_ids), top_k, document_id=document_id
        )

    async def retrieve(
        self,
        question: str,
        space_ids: Collection[int],
        top_k: int | None = None,
        *,
        document_id: UUID | None = None,
    ) -> list[SearchHit]:
        """`document_id` restreint à UN document ; il doit déjà être lisible (contrôlé
        par l'appelant), et le filtre par espaces s'applique quand même."""
        if not space_ids:
            return []  # aucun espace lisible : rien à chercher (et aucune requête SQL)
        # Borné : sinon un client envoie top_k=100000 et fait tourner le reranker
        # sur toute la base.
        k = max(1, min(top_k or self._top_k, MAX_TOP_K))
        query_vector = await self._embedder.embed_query(question)
        hits = await self._chunks.search(
            question, query_vector, space_ids, max(self._retrieve_k, k), document_id
        )
        if not hits:
            return []
        if self._reranker is None:
            return hits[:k]
        ranked = await self._reranker.rerank(question, hits, k)
        if self._min_score is not None:
            ranked = [h for h in ranked if (h.rerank_score or 0.0) >= self._min_score]
        return ranked
