"""Service Jobs : ingestion asynchrone. Le contrôleur dépose un job (202 Accepted),
le worker le traite. Un PDF scanné de 300 pages, c'est plusieurs minutes d'OCR :
impossible pendant une requête HTTP (délais des proxys)."""

import logging
from uuid import UUID

from app.core.errors import DomainError, LLMUnavailableError, NotFoundError
from app.models.job import IngestionJob
from app.models.principal import Principal
from app.services.document_service import DocumentService
from app.services.interfaces import JobStore

logger = logging.getLogger(__name__)


class JobService:
    """Erreur métier (fichier corrompu, conflit...) : échec définitif, réessayer ne
    changerait rien. Autre erreur (base, réseau, LLM de vision) : nouvel essai,
    jusqu'à `max_attempts`."""

    def __init__(
        self,
        jobs: JobStore,
        documents: DocumentService,
        *,
        max_attempts: int = 3,
        stale_after_seconds: int = 1800,
    ) -> None:
        self._jobs = jobs
        self._documents = documents
        self._max_attempts = max_attempts
        self._stale_after = stale_after_seconds

    async def submit(
        self,
        principal: Principal,
        content: bytes,
        filename: str,
        *,
        space_id: int,
        replace: bool = False,
    ) -> IngestionJob:
        # Contrôles rapides tout de suite : le client reçoit 403/413/415 sans attendre.
        source, _ = self._documents.check_upload(principal, content, filename, space_id)
        job = IngestionJob(
            filename=source,
            owner_id=principal.user_id,
            space_id=space_id,
            replace=replace,
            content=content,
            size_bytes=len(content),
        )
        await self._jobs.add(job)
        job.content = None  # ne pas garder 25 Mo en mémoire plus que nécessaire
        return job

    async def get(self, principal: Principal, job_id: UUID) -> IngestionJob:
        job = await self._jobs.get(job_id)
        # Seul l'auteur voit son job (on ne révèle pas les noms de fichiers des autres).
        if job is None or job.owner_id != principal.user_id:
            raise NotFoundError("Tâche introuvable.")
        return job

    async def process_next(self) -> bool:
        """Traite UN job. Renvoie False s'il n'y avait rien à faire."""
        job = await self._jobs.claim_next(self._stale_after, self._max_attempts)
        if job is None:
            return False
        try:
            result = await self._documents.ingest(
                job.content or b"",
                job.filename,
                space_id=job.space_id,
                replace=job.replace,
                uploaded_by=job.owner_id,
            )
        except LLMUnavailableError as exc:
            await self._fail(job, str(exc), transient=True)
        except DomainError as exc:
            await self._fail(job, str(exc), transient=False)
        except Exception:
            logger.exception("Échec inattendu du job %s", job.id)
            await self._fail(job, "Erreur interne pendant l'indexation.", transient=True)
        else:
            await self._jobs.mark_succeeded(
                job.id,
                result.document.id,
                {"chunks_count": result.chunks_count, "skipped": result.skipped},
            )
        return True

    async def _fail(self, job: IngestionJob, error: str, *, transient: bool) -> None:
        retry = transient and job.attempts < self._max_attempts
        await self._jobs.mark_failed(job.id, error, retry=retry)
