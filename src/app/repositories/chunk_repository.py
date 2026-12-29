from collections.abc import Collection, Sequence
from uuid import UUID

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.models.locator import Locator
from app.models.search import SearchHit
from app.models.segment import SegmentKind
from app.repositories._vector import to_vector_literal

_SEARCH = """
SELECT chunk_id, document_id, source, space_id, page, section, kind, content,
       rrf_score, dense_rank, sparse_rank
FROM rag_search(%s, %s::vector, %s::int[], %s, 60, %s::uuid)
"""


class ChunkRepository:
    """Appelle la fonction SQL `rag_search` (vecteurs + plein texte + fusion RRF).
    `space_ids` vient toujours des droits SJDOC du Principal, jamais du client."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def search(
        self,
        query_text: str,
        query_embedding: Sequence[float],
        space_ids: Collection[int],
        limit: int,
        document_id: UUID | None = None,
    ) -> list[SearchHit]:
        params = (
            query_text,
            to_vector_literal(query_embedding),
            list(space_ids),
            limit,
            document_id,
        )
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(_SEARCH, params)
            rows = await cur.fetchall()
        return [
            SearchHit(
                chunk_id=row["chunk_id"],
                source=row["source"],
                space_id=row["space_id"],
                locator=Locator(page=row["page"], section=row["section"]),
                kind=SegmentKind(row["kind"]),
                content=row["content"],
                rrf_score=row["rrf_score"],
                dense_rank=row["dense_rank"],
                sparse_rank=row["sparse_rank"],
                document_id=row["document_id"],
            )
            for row in rows
        ]
