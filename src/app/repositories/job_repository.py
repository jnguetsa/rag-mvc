from typing import Any
from uuid import UUID

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.models.job import IngestionJob, JobStatus

_COLUMNS = """id, filename, owner_id, space_id, replace, status, size_bytes, document_id,
              result, error, attempts, created_at, finished_at"""

# FOR UPDATE SKIP LOCKED : plusieurs workers peuvent tourner en parallèle sans jamais
# prendre le même job. Un job RUNNING depuis trop longtemps (worker tué) est repris.
_CLAIM = f"""
UPDATE rag_ingestion_jobs j
SET status = 'running', attempts = j.attempts + 1, started_at = now()
WHERE j.id = (
    SELECT id FROM rag_ingestion_jobs
    WHERE status = 'pending'
       OR (status = 'running' AND started_at < now() - make_interval(secs => %s)
           AND attempts < %s)
    ORDER BY created_at
    FOR UPDATE SKIP LOCKED
    LIMIT 1
)
RETURNING {_COLUMNS}, content
"""

# Un fichier qui fait planter le worker (mémoire, segfault d'une bibliothèque C) serait
# sinon repris indéfiniment : au-delà de max_attempts, échec définitif.
_GIVE_UP = """
UPDATE rag_ingestion_jobs
SET status = 'failed', content = NULL, finished_at = now(),
    error = 'Le traitement a été interrompu trop de fois (fichier problématique ?).'
WHERE status = 'running' AND started_at < now() - make_interval(secs => %s) AND attempts >= %s
"""


def _to_job(row: dict[str, Any]) -> IngestionJob:
    return IngestionJob(
        id=row["id"],
        filename=row["filename"],
        owner_id=row["owner_id"],
        space_id=row["space_id"],
        replace=row["replace"],
        status=JobStatus(row["status"]),
        size_bytes=row["size_bytes"],
        document_id=row["document_id"],
        result=row["result"] or {},
        error=row["error"],
        attempts=row["attempts"],
        created_at=row["created_at"],
        finished_at=row["finished_at"],
        content=bytes(row["content"]) if row.get("content") is not None else None,
    )


class JobRepository:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def add(self, job: IngestionJob) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                """INSERT INTO rag_ingestion_jobs
                   (id, filename, owner_id, space_id, replace, status, content, size_bytes)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    job.id,
                    job.filename,
                    job.owner_id,
                    job.space_id,
                    job.replace,
                    job.status.value,
                    job.content,
                    job.size_bytes,
                ),
            )

    async def get(self, job_id: UUID) -> IngestionJob | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(f"SELECT {_COLUMNS} FROM rag_ingestion_jobs WHERE id = %s", (job_id,))
            row = await cur.fetchone()
        return _to_job(row) if row else None

    async def claim_next(self, stale_after_seconds: int, max_attempts: int) -> IngestionJob | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(_GIVE_UP, (stale_after_seconds, max_attempts))
            await cur.execute(_CLAIM, (stale_after_seconds, max_attempts))
            row = await cur.fetchone()
        return _to_job(row) if row else None

    async def mark_succeeded(self, job_id: UUID, document_id: UUID, result: dict[str, Any]) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                """UPDATE rag_ingestion_jobs
                   SET status = 'succeeded', document_id = %s, result = %s, error = NULL,
                       content = NULL, finished_at = now()
                   WHERE id = %s""",
                (document_id, Jsonb(result), job_id),
            )

    async def mark_failed(self, job_id: UUID, error: str, *, retry: bool) -> None:
        async with self._pool.connection() as conn:
            if retry:
                await conn.execute(
                    "UPDATE rag_ingestion_jobs SET status = 'pending', error = %s WHERE id = %s",
                    (error, job_id),
                )
            else:
                await conn.execute(
                    """UPDATE rag_ingestion_jobs
                       SET status = 'failed', error = %s, content = NULL, finished_at = now()
                       WHERE id = %s""",
                    (error, job_id),
                )

    async def purge_finished(self, older_than_days: int = 30) -> int:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """DELETE FROM rag_ingestion_jobs
                   WHERE status IN ('succeeded', 'failed')
                     AND finished_at < now() - make_interval(days => %s)""",
                (older_than_days,),
            )
            return cur.rowcount
