import tempfile

from fakes import FakeEmbedder, FakeLoader, FakeSplitter, InMemoryDocuments, InMemoryJobs

from app.core.errors import ExtractionError
from app.models.job import JobStatus
from app.models.media_type import MediaType
from app.models.principal import Principal
from app.models.segment import ExtractedSegment
from app.repositories.file_storage import LocalFileStorage
from app.services.document_service import DocumentService
from app.services.extraction.loader_registry import LoaderRegistry
from app.services.job_service import JobService

SPACE = 2
USER = Principal("1", readable=frozenset({SPACE}), writable=frozenset({SPACE}))


class BrokenLoader(FakeLoader):
    def __init__(self, exc: Exception) -> None:
        super().__init__(MediaType.TEXT, [])
        self.exc = exc

    async def load(self, content, filename):
        raise self.exc


def _setup(loader):
    jobs, docs = InMemoryJobs(), InMemoryDocuments()
    documents = DocumentService(
        LoaderRegistry([loader]),
        FakeSplitter(),
        FakeEmbedder(),
        docs,
        LocalFileStorage(tempfile.mkdtemp()),
        max_bytes=10_000,
        pipeline_version="v1",
    )
    return jobs, docs, JobService(jobs, documents, max_attempts=2)


async def test_job_success_clears_content() -> None:
    jobs, docs, service = _setup(FakeLoader(MediaType.TEXT, [ExtractedSegment("bonjour")]))
    job = await service.submit(USER, b"bonjour", "a.txt", space_id=SPACE)
    assert job.status is JobStatus.PENDING
    assert await service.process_next() is True
    stored = jobs.jobs[job.id]
    assert stored.status is JobStatus.SUCCEEDED and stored.content is None and len(docs.docs) == 1
    assert await service.process_next() is False


async def test_domain_error_is_final_unexpected_error_is_retried() -> None:
    jobs, _, service = _setup(BrokenLoader(ExtractionError("PDF corrompu")))
    job = await service.submit(USER, b"x", "a.txt", space_id=SPACE)
    await service.process_next()
    assert jobs.jobs[job.id].status is JobStatus.FAILED

    jobs, _, service = _setup(BrokenLoader(ConnectionError("base")))
    job = await service.submit(USER, b"x", "a.txt", space_id=SPACE)
    await service.process_next()
    assert jobs.jobs[job.id].status is JobStatus.PENDING  # 1er essai : on réessaiera
    await service.process_next()
    assert jobs.jobs[job.id].status is JobStatus.FAILED  # max_attempts atteint
    assert jobs.jobs[job.id].error == "Erreur interne pendant l'indexation."
