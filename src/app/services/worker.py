import asyncio
import contextlib
import logging

from app.services.job_service import JobService

logger = logging.getLogger(__name__)


class IngestionWorker:
    """Boucle : traite les jobs tant qu'il y en a, sinon attend `poll_seconds`.
    Peut tourner dans le processus de l'API (développement) ou seul (python -m app.worker_main),
    en un ou plusieurs exemplaires (SKIP LOCKED côté base)."""

    def __init__(self, jobs: JobService, *, poll_seconds: float = 2.0) -> None:
        self._jobs = jobs
        self._poll = poll_seconds
        self._task: asyncio.Task[None] | None = None

    async def run_forever(self) -> None:
        while True:
            try:
                worked = await self._jobs.process_next()
            except Exception:  # base indisponible... : on attend et on réessaie
                logger.exception("Erreur du worker d'ingestion")
                worked = False
            if not worked:
                await asyncio.sleep(self._poll)

    def start(self) -> None:
        self._task = asyncio.create_task(self.run_forever(), name="ingestion-worker")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
