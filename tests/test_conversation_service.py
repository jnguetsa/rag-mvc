"""Conversations : arrêt, reprise après coupure, échec puis relance, propriété."""

import asyncio
import tempfile
from uuid import uuid4

import pytest
from fakes import (
    FakeEmbedder,
    FakeLLM,
    FakeLoader,
    FakeSplitter,
    InMemoryConversations,
    InMemoryDocuments,
    InMemorySearcher,
)

from app.core.errors import AuthenticationError, LLMUnavailableError, NotFoundError
from app.models.conversation import MessageStatus
from app.models.media_type import MediaType
from app.models.principal import Principal
from app.models.segment import ExtractedSegment
from app.repositories.file_storage import LocalFileStorage
from app.services.answer_service import AnswerService
from app.services.conversation_service import ConversationService
from app.services.document_service import DocumentService
from app.services.extraction.loader_registry import LoaderRegistry
from app.services.generation_hub import GenerationHub
from app.services.search_service import SearchService

SPACE = 2
ALICE = Principal("1", readable=frozenset({0, SPACE}), writable=frozenset({SPACE}))
BOB = Principal("2", readable=frozenset({0, SPACE}))


async def _setup(llm: FakeLLM):
    docs = InMemoryDocuments()
    documents = DocumentService(
        LoaderRegistry(
            [FakeLoader(MediaType.TEXT, [ExtractedSegment("Le préavis est de trente jours.")])]
        ),
        FakeSplitter(),
        FakeEmbedder(),
        docs,
        LocalFileStorage(tempfile.mkdtemp()),
        max_bytes=10_000,
        pipeline_version="v1",
    )
    await documents.ingest_as(ALICE, b"x", "a.txt", space_id=SPACE)
    answers = AnswerService(SearchService(FakeEmbedder(), InMemorySearcher(docs), None), llm)
    store = InMemoryConversations()
    return ConversationService(store, answers, documents, GenerationHub()), store


async def _collect(events):
    return [e async for e in events]


async def test_stop_keeps_partial_text() -> None:
    service, store = await _setup(FakeLLM("Trente jours de préavis [a.txt, document].", delay=0.05))
    cid, qid = uuid4(), uuid4()
    events = await service.send(ALICE, cid, qid, "Quel préavis ?")
    seen = []
    async for e in events:
        seen.append(e)
        if e.kind == "token" and e.seq == 2:
            await service.stop(ALICE, qid)
    final = seen[-1]
    assert final.kind == "done" and final.message.status is MessageStatus.STOPPED
    assert final.message.content == "Trente jours" and final.message.citations == ()
    # Renvoyer la question arrêtée ne relance pas la rédaction.
    again = await _collect(await service.send(ALICE, cid, qid, "Quel préavis ?"))
    assert again[-1].message.status is MessageStatus.STOPPED


async def test_reconnect_resumes_after_last_event_and_generation_survives_disconnect() -> None:
    service, _ = await _setup(FakeLLM("Trente jours de préavis [a.txt, document].", delay=0.02))
    cid, qid = uuid4(), uuid4()
    first = await service.send(ALICE, cid, qid, "Quel préavis ?")
    received = []
    async for e in first:  # le téléphone perd le réseau après 2 morceaux
        received.append(e)
        if e.kind == "token" and e.seq == 2:
            break
    await first.aclose()
    resumed = await _collect(await service.send(ALICE, cid, qid, "Quel préavis ?", after=2))
    tokens = [e for e in resumed if e.kind == "token"]
    assert tokens[0].seq == 3  # pas de doublon
    text = "".join(e.text for e in received if e.kind == "token") + "".join(e.text for e in tokens)
    assert resumed[-1].kind == "done" and resumed[-1].message.content == text


async def test_llm_failure_is_recorded_then_retried_on_resend() -> None:
    llm = FakeLLM("Trente jours [a.txt, document].", error=LLMUnavailableError("indisponible"))
    service, store = await _setup(llm)
    cid, qid = uuid4(), uuid4()
    failed = await _collect(await service.send(ALICE, cid, qid, "Quel préavis ?"))
    assert failed[-1].kind == "error" and failed[-1].error == "LLMUnavailableError"
    assert failed[-1].message.status is MessageStatus.FAILED
    llm.error = None
    retried = await _collect(await service.send(ALICE, cid, qid, "Quel préavis ?"))
    assert retried[-1].kind == "done" and retried[-1].message.status is MessageStatus.COMPLETE
    replies = [m for m in store.msgs.values() if m.reply_to == qid]
    assert len(replies) == 1  # même réponse réutilisée, pas de doublon


async def test_concurrent_resends_share_one_generation() -> None:
    llm = FakeLLM("Trente jours [a.txt, document].", delay=0.02)
    service, _ = await _setup(llm)
    cid, qid = uuid4(), uuid4()
    runs = await asyncio.gather(
        *[_collect(await service.send(ALICE, cid, qid, "Quel préavis ?")) for _ in range(3)]
    )
    assert len(llm.prompts) == 1
    assert len({r[-1].message.id for r in runs}) == 1


async def test_ownership_and_anonymous() -> None:
    service, _ = await _setup(FakeLLM("Trente jours [a.txt, document]."))
    cid, qid = uuid4(), uuid4()
    await _collect(await service.send(ALICE, cid, qid, "Quel préavis ?"))
    with pytest.raises(NotFoundError):
        await service.send(BOB, cid, uuid4(), "intrusion")
    with pytest.raises(NotFoundError):  # réutiliser l'id de question d'un autre
        await service.send(BOB, uuid4(), qid, "Quel préavis ?")
    with pytest.raises(NotFoundError):
        await service.stop(BOB, qid)
    with pytest.raises(AuthenticationError):
        await service.send(Principal.anonymous(), uuid4(), uuid4(), "x")
    with pytest.raises(NotFoundError):  # document inexistant ou illisible
        await service.send(ALICE, cid, uuid4(), "x", document_id=uuid4())


async def test_conversation_deleted_while_writing_ends_cleanly() -> None:
    service, _ = await _setup(FakeLLM("Trente jours de préavis [a.txt, document].", delay=0.02))
    cid, qid = uuid4(), uuid4()
    events = await service.send(ALICE, cid, qid, "Quel préavis ?")
    seen = []
    async for e in events:
        seen.append(e)
        if e.kind == "token" and e.seq == 1:
            await service.delete(ALICE, cid)
    assert seen[-1].kind == "done" and seen[-1].message is None
