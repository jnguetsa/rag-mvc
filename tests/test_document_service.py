import tempfile

import pytest
from fakes import FakeEmbedder, FakeLoader, FakeSplitter, InMemoryDocuments

from app.core.errors import ConflictError, ForbiddenError, InvalidInputError, NotFoundError
from app.models.media_type import MediaType
from app.models.principal import Principal
from app.models.segment import ExtractedSegment
from app.repositories.file_storage import LocalFileStorage
from app.services.document_service import DocumentService
from app.services.extraction.loader_registry import LoaderRegistry

ROOT, SPACE, OTHER = 1, 2, 3
# Admin de SPACE (enfant de ROOT) : lit ROOT et SPACE, dépose dans SPACE.
MEMBER = Principal("1", readable=frozenset({ROOT, SPACE}), writable=frozenset({SPACE}))
READER = Principal("2", readable=frozenset({ROOT, SPACE}))  # simple membre de SPACE


def _service(docs: InMemoryDocuments, loader: FakeLoader, version: str = "v1") -> DocumentService:
    return DocumentService(
        LoaderRegistry([loader]),
        FakeSplitter(),
        FakeEmbedder(),
        docs,
        LocalFileStorage(tempfile.mkdtemp()),
        max_bytes=1024 * 1024,
        pipeline_version=version,
    )


def _loader() -> FakeLoader:
    return FakeLoader(MediaType.TEXT, [ExtractedSegment("Le préavis est de trente jours.")])


async def test_unchanged_file_is_skipped_but_pipeline_change_reindexes() -> None:
    docs, loader = InMemoryDocuments(), _loader()
    first = await _service(docs, loader).ingest_as(MEMBER, b"contenu", "a.txt", space_id=SPACE)
    again = await _service(docs, loader).ingest_as(MEMBER, b"contenu", "a.txt", space_id=SPACE)
    assert not first.skipped and again.skipped and loader.calls == 1

    reindexed = await _service(docs, loader, "v2").ingest_as(
        MEMBER, b"contenu", "a.txt", space_id=SPACE
    )
    assert not reindexed.skipped and loader.calls == 2
    assert reindexed.document.id == first.document.id


async def test_same_name_different_content_needs_replace() -> None:
    docs, loader = InMemoryDocuments(), _loader()
    service = _service(docs, loader)
    await service.ingest_as(MEMBER, b"v1", "a.txt", space_id=SPACE)
    with pytest.raises(ConflictError):
        await service.ingest_as(MEMBER, b"v2", "a.txt", space_id=SPACE)
    result = await service.ingest_as(MEMBER, b"v2", "a.txt", space_id=SPACE, replace=True)
    assert not result.skipped and len(docs.docs) == 1


async def test_permissions_come_only_from_sjdoc_lists() -> None:
    service = _service(InMemoryDocuments(), _loader())
    with pytest.raises(ForbiddenError):  # ROOT lisible mais pas de droit de dépôt
        await service.ingest_as(MEMBER, b"x", "a.txt", space_id=ROOT)
    with pytest.raises(ForbiddenError):  # simple membre : ne dépose jamais
        await service.ingest_as(READER, b"x", "a.txt", space_id=SPACE)
    with pytest.raises(ForbiddenError):  # espace inconnu de ses droits
        await service.ingest_as(MEMBER, b"x", "a.txt", space_id=OTHER)


async def test_reader_sees_but_cannot_delete() -> None:
    docs = InMemoryDocuments()
    service = _service(docs, _loader())
    result = await service.ingest_as(MEMBER, b"x", "a.txt", space_id=SPACE)
    assert [d.source for d in await service.list_visible(READER)] == ["a.txt"]
    with pytest.raises(ForbiddenError):
        await service.delete(READER, result.document.id)
    assert await service.list_visible(Principal("3")) == []  # aucun espace : rien


async def test_delete_hides_other_spaces() -> None:
    docs = InMemoryDocuments()
    service = _service(docs, _loader())
    result = await service.ingest_as(MEMBER, b"x", "a.txt", space_id=SPACE)
    with pytest.raises(NotFoundError):  # bob ne doit même pas savoir que le document existe
        await service.delete(
            Principal("9", frozenset({OTHER}), frozenset({OTHER})), result.document.id
        )
    await service.delete(MEMBER, result.document.id)
    assert docs.docs == {}


@pytest.mark.parametrize("name", ["../etc/passwd.txt", "a\nb.txt", "", "x" * 600 + ".txt"])
async def test_rejects_bad_filenames(name: str) -> None:
    with pytest.raises(InvalidInputError):
        await _service(InMemoryDocuments(), _loader()).ingest_as(MEMBER, b"x", name, space_id=SPACE)
