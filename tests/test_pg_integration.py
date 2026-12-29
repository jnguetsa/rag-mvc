"""Tests sur un VRAI PostgreSQL + pgvector (requêtes SQL, upsert, rag_search, SKIP LOCKED).

    RAG_TEST_DSN=postgresql://rag@localhost:5433/rag_test pytest tests/test_pg_integration.py

⚠️ La base indiquée est VIDÉE puis recréée. Ne pointez jamais vers une vraie base."""

import asyncio
import os
from pathlib import Path

import psycopg
import pytest
from fakes import FakeEmbedder

from app.core.database import create_pool
from app.models.chunk import Chunk
from app.models.document import Document
from app.models.job import IngestionJob, JobStatus
from app.models.locator import Locator
from app.models.media_type import MediaType
from app.models.segment import SegmentKind
from app.repositories.chunk_repository import ChunkRepository
from app.repositories.document_repository import DocumentRepository
from app.repositories.job_repository import JobRepository

DSN = os.environ.get("RAG_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="RAG_TEST_DSN non défini")
ROOT = Path(__file__).parents[1]
PAGE_1 = Locator(page=1)


MIGRATIONS = [
    ROOT / "tests/sql/001_assumed_schema.sql",
    *sorted((ROOT / "migrations").glob("*.sql")),
]


def _reset(upto: str | None = None) -> None:
    """Base vide, puis les migrations dans l'ordre (jusqu'à `upto` exclu)."""
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        for sql in MIGRATIONS:
            if upto and sql.name.startswith(upto):
                break
            conn.execute(sql.read_text())


@pytest.fixture
async def pool():
    _reset()
    p = create_pool(DSN)
    await p.open()
    yield p
    await p.close()


async def _add(repo, embedder, source, space, text, locator=PAGE_1):
    doc = Document(source, MediaType.PDF, "h1", space)
    vec = tuple((await embedder.embed_documents([text]))[0])
    return await repo.save_with_chunks(
        doc, [Chunk(doc.id, space, 0, text, locator, SegmentKind.TEXT, vec)]
    )


async def test_upsert_search_and_space_isolation(pool) -> None:
    repo, searcher, emb = DocumentRepository(pool), ChunkRepository(pool), FakeEmbedder()
    racine, space, other = 1, 2, 3  # idEspace SJDOC
    guide = await _add(repo, emb, "guide.pdf", racine, "La cantine ouvre à midi.")
    mine = await _add(
        repo,
        emb,
        "contrat.docx",
        space,
        "Le préavis de démission est fixé à trente jours calendaires.",
        Locator(section="Contrat > Article 3"),
    )
    await _add(repo, emb, "secret.docx", other, "Le préavis de démission est confidentiel.")

    # Upsert : même espace + même nom = même ligne ; même nom dans un AUTRE espace = autre ligne.
    again = await _add(repo, emb, "guide.pdf", racine, "La cantine ouvre à 11 h 30.")
    assert again.id == guide.id
    assert (await repo.find_by_source(racine, "guide.pdf")).chunks_count == 1
    ailleurs = await _add(repo, emb, "guide.pdf", other, "Autre guide.")
    assert ailleurs.id != guide.id and await repo.find_by_source(space, "guide.pdf") is None

    question = "quelle est la durée du préavis de démission"
    hits = await searcher.search(question, await emb.embed_query(question), [racine, space], 5)
    assert hits[0].source == "contrat.docx" and hits[0].space_id == space
    assert hits[0].locator.section == "Contrat > Article 3"
    assert hits[0].sparse_rank == 1  # la branche plein texte (en OU) trouve le passage
    assert "secret.docx" not in {h.source for h in hits}
    assert await searcher.search(question, await emb.embed_query(question), [], 5) == []

    listing = await repo.list_for_spaces([racine, space], limit=10, offset=0)
    assert {(d.source, d.space_id) for d in listing} == {
        ("guide.pdf", racine),
        ("contrat.docx", space),
    }
    assert await repo.delete(mine.id) and await repo.get(mine.id) is None


async def test_space_id_is_mandatory_and_not_negative(pool) -> None:
    async with pool.connection() as conn:
        for bad in ("NULL", "-1"):
            with pytest.raises(psycopg.errors.IntegrityError):
                async with conn.transaction():
                    await conn.execute(
                        "INSERT INTO rag_documents (id, space_id, source, content_hash) "
                        f"VALUES (gen_random_uuid(), {bad}, 'a', 'h')"
                    )


def test_migration_004_refuses_existing_uuid_data() -> None:
    _reset(upto="004")
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO rag_documents (id, space_id, source, content_hash) "
            "VALUES (gen_random_uuid(), gen_random_uuid(), 'a', 'h')"
        )
        with pytest.raises(psycopg.errors.RaiseException, match="TRUNCATE"):
            conn.execute((ROOT / "migrations/004_espaces_sjdoc.sql").read_text())
        conn.execute("ROLLBACK")  # le BEGIN du script a laissé une transaction annulée
        # rien n'a changé : toujours en uuid
        col = conn.execute(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_name = 'rag_documents' AND column_name = 'space_id'"
        ).fetchone()
        assert col == ("uuid",)


async def test_job_claim_is_exclusive_and_gives_up(pool) -> None:
    jobs = JobRepository(pool)
    job = IngestionJob("a.txt", "10", 2, False, content=b"abc", size_bytes=3)
    await jobs.add(job)
    claimed = await asyncio.gather(*(jobs.claim_next(60, 3) for _ in range(5)))
    winners = [c for c in claimed if c is not None]
    assert len(winners) == 1 and winners[0].content == b"abc"

    # Worker "mort" : le job reste RUNNING. Après le délai, il est repris...
    async with pool.connection() as conn:
        await conn.execute("UPDATE rag_ingestion_jobs SET started_at = now() - interval '1 hour'")
    assert (await jobs.claim_next(60, 3)).attempts == 2
    # ... jusqu'à épuisement des essais, puis abandonné.
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE rag_ingestion_jobs SET started_at = now() - interval '1 hour', attempts = 3"
        )
    assert await jobs.claim_next(60, 3) is None
    final = await jobs.get(job.id)
    assert final.status is JobStatus.FAILED and "interrompu" in final.error


# --- 005 : corpus commun, filtre par document, conversations -----------------------------
async def test_common_corpus_and_document_filter(pool) -> None:
    repo, searcher, emb = DocumentRepository(pool), ChunkRepository(pool), FakeEmbedder()
    public = await _add(
        repo, emb, "reglement.pdf", 0, "Le préavis de démission est de trente jours."
    )
    other = await _add(repo, emb, "contrat.pdf", 2, "Le préavis de démission est de deux mois.")
    q = "préavis de démission"
    vec = await emb.embed_query(q)
    both = await searcher.search(q, vec, [0, 2], 5)
    assert {h.document_id for h in both} == {public.id, other.id}
    only = await searcher.search(q, vec, [0, 2], 5, other.id)
    assert {h.source for h in only} == {"contrat.pdf"} and only[0].document_id == other.id
    # Le filtre par document ne contourne pas le filtre par espaces.
    assert await searcher.search(q, vec, [0], 5, other.id) == []


async def test_conversation_repository_idempotence_history_and_sync(pool) -> None:
    from uuid import uuid4

    from app.models.conversation import Message, MessageStatus, Role
    from app.repositories.conversation_repository import ConversationRepository

    store = ConversationRepository(pool)
    cid = uuid4()
    conv = await store.ensure(cid, "20", "Absences")
    assert conv.owner_id == "20" and (await store.ensure(cid, "30", "intrus")).owner_id == "20"

    async def exchange(text, answer, refused=False):
        q = await store.add_question(
            Message(cid, "20", Role.USER, text, id=uuid4(), options={"language": "fr"})
        )
        again = await store.add_question(Message(cid, "20", Role.USER, "autre texte", id=q.id))
        assert again.content == text  # idempotent : la première version reste
        reply, created = await store.claim_reply(q)
        dup, created2 = await store.claim_reply(q)
        assert created and not created2 and dup.id == reply.id
        await store.finish_reply(
            reply.id,
            content=answer,
            status=MessageStatus.COMPLETE,
            refused=refused,
            citations=[{"source": "a.pdf", "label": "a.pdf, p. 1", "location": "p. 1", "page": 1}],
        )
        return q

    await exchange("Q1", "R1")
    await exchange("Q2", "refus", refused=True)
    await exchange("Q3", "R3")
    q4 = await exchange("Q4", "R4")
    hist = await store.history(cid, before=q4.created_at, since=None, exchanges=3)
    assert hist == [("Q1", "R1"), ("Q3", "R3")]  # refus exclu, ordre chronologique
    assert await store.history(cid, before=q4.created_at, since=None, exchanges=1) == [("Q3", "R3")]

    msgs = await store.messages(cid, limit=50, offset=0)
    assert [m.role.value for m in msgs][:2] == ["user", "assistant"] and len(msgs) == 8
    assert msgs[1].citations[0]["page"] == 1

    full = await store.changes("20", 0, 1000)
    assert len(full.messages) == 8 and len(full.conversations) == 1 and not full.has_more
    page = await store.changes("20", 0, 3)
    assert page.has_more and page.cursor > 0
    assert (await store.changes("30", 0, 1000)).messages == ()

    reset = await store.update(cid, saved=True, reset_context=True)
    assert reset.saved and reset.context_from is not None
    assert (
        await store.history(
            cid, before=reset.context_from.replace(year=2100), since=reset.context_from, exchanges=3
        )
        == []
    )
    assert [c.id for c in await store.list_for("20", saved_only=True, limit=10, offset=0)] == [cid]

    cursor = (await store.changes("20", 0, 1000)).cursor
    await store.delete(cid)
    after = await store.changes("20", cursor, 1000)
    assert after.conversations[0].deleted and after.messages == ()
    assert await store.list_for("20", saved_only=False, limit=10, offset=0) == []


def test_migration_005_allows_space_zero_only_as_common_corpus() -> None:
    _reset()
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO rag_documents (id, space_id, source, content_hash) "
            "VALUES (gen_random_uuid(), 0, 'a', 'h')"
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO rag_documents (id, space_id, source, content_hash) "
                "VALUES (gen_random_uuid(), -1, 'b', 'h')"
            )
