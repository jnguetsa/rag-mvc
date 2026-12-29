import asyncio
from collections.abc import Sequence
from dataclasses import replace

from sentence_transformers import CrossEncoder

from app.models.search import SearchHit


class CrossEncoderReranker:
    """Reclasse les candidats avec un cross-encoder (lit question + passage ensemble).
    Les scores ne sont pas bornés : seule leur comparaison a un sens."""

    def __init__(self, model_name: str) -> None:
        self._model = CrossEncoder(model_name)

    def _rerank_sync(self, question: str, hits: Sequence[SearchHit], top_k: int) -> list[SearchHit]:
        scores = self._model.predict([(question, h.content) for h in hits])
        ranked = sorted(zip(hits, scores, strict=True), key=lambda pair: pair[1], reverse=True)
        return [replace(hit, rerank_score=float(score)) for hit, score in ranked[:top_k]]

    async def rerank(self, question: str, hits: Sequence[SearchHit], top_k: int) -> list[SearchHit]:
        return await asyncio.to_thread(self._rerank_sync, question, hits, top_k)
