from collections.abc import Collection, Sequence
from typing import Any
from uuid import UUID

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.models.chunk import Chunk
from app.models.document import Document
from app.models.media_type import MediaType
from app.repositories._vector import to_vector_literal

_SELECT = """
SELECT d.id, d.space_id, d.source, d.media_type, d.content_hash, d.metadata, d.updated_at,
       (SELECT count(*) FROM rag_chunks c WHERE c.document_id = d.id) AS chunks_count
FROM rag_documents d
"""

# La cible ON CONFLICT doit correspondre EXACTEMENT à un index unique existant :
# voir rag_documents_space_source_key dans migrations/004_espaces_sjdoc.sql.
_UPSERT_DOCUMENT = """
INSERT INTO rag_documents (id, space_id, source, content_hash, media_type, metadata, updated_at)
VALUES (%s, %s, %s, %s, %s, %s, now())
ON CONFLICT (space_id, source)
DO UPDATE SET content_hash = EXCLUDED.content_hash,
              media_type   = EXCLUDED.media_type,
              metadata     = EXCLUDED.metadata,
              updated_at   = now()
RETURNING id, updated_at
"""

_INSERT_CHUNK = """
INSERT INTO rag_chunks
    (document_id, space_id, chunk_index, page, section, kind, content, embedding)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s::vector)
"""


def _to_document(row: dict[str, Any]) -> Document:
    return Document(
        id=row["id"],
        space_id=row["space_id"],
        source=row["source"],
        media_type=MediaType(row["media_type"]),
        content_hash=row["content_hash"],
        metadata=row["metadata"] or {},
        updated_at=row["updated_at"],
        chunks_count=row["chunks_count"],
    )


class DocumentRepository:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def find_by_source(self, space_id: int, source: str) -> Document | None:
        sql = _SELECT + "WHERE d.space_id = %s AND d.source = %s"
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, (space_id, source))
            row = await cur.fetchone()
        return _to_document(row) if row else None

    async def get(self, document_id: UUID) -> Document | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(_SELECT + "WHERE d.id = %s", (document_id,))
            row = await cur.fetchone()
        return _to_document(row) if row else None

    async def save_with_chunks(self, document: Document, chunks: Sequence[Chunk]) -> Document:
        async with self._pool.connection() as conn:
            async with conn.transaction():  # tout ou rien
                cur = await conn.execute(
                    _UPSERT_DOCUMENT,
                    (
                        document.id,
                        document.space_id,
                        document.source,
                        document.content_hash,
                        document.media_type.value,
                        Jsonb(document.metadata),
                    ),
                )
                row = await cur.fetchone()
                if row is None:
                    raise RuntimeError("L'upsert du document n'a renvoyé aucune ligne.")
                document.id, document.updated_at = row[0], row[1]

                await conn.execute("DELETE FROM rag_chunks WHERE document_id = %s", (document.id,))
                async with conn.cursor() as insert:
                    await insert.executemany(
                        _INSERT_CHUNK,
                        [
                            (
                                document.id,
                                document.space_id,
                                chunk.index,
                                chunk.locator.page,
                                chunk.locator.section,
                                chunk.kind.value,
                                chunk.content,
                                to_vector_literal(chunk.embedding),
                            )
                            for chunk in chunks
                        ],
                    )
        document.chunks_count = len(chunks)
        return document

    async def delete(self, document_id: UUID) -> bool:
        async with self._pool.connection() as conn:
            cur = await conn.execute("DELETE FROM rag_documents WHERE id = %s", (document_id,))
            return cur.rowcount > 0  # les chunks partent en cascade

    async def list_for_spaces(
        self, space_ids: Collection[int], *, limit: int, offset: int
    ) -> list[Document]:
        sql = (
            _SELECT
            + "WHERE d.space_id = ANY(%s::int[]) "
            + "ORDER BY d.updated_at DESC, d.id LIMIT %s OFFSET %s"
        )
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, (list(space_ids), limit, offset))
            rows = await cur.fetchall()
        return [_to_document(row) for row in rows]
