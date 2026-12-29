"""Faux adaptateurs en mémoire : les cas d'usage se testent sans réseau, sans GPU,
sans base de données."""

import hashlib
import math
import re
from collections.abc import Collection, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from app.models.chunk import Chunk
from app.models.conversation import Changes, Conversation, Message, MessageStatus, Role
from app.models.document import Document
from app.models.job import IngestionJob, JobStatus
from app.models.search import SearchHit
from app.models.segment import ExtractedSegment

DIM = 384


class FakeEmbedder:
    """Sac de mots haché : deux textes qui partagent des mots ont des vecteurs proches."""

    dimension = DIM

    def _vector(self, text: str) -> list[float]:
        v = [0.0] * DIM
        for word in re.findall(r"\w+", text.lower()):
            v[int(hashlib.md5(word.encode()).hexdigest(), 16) % DIM] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


class FakeSplitter:
    def __init__(self, size: int = 400) -> None:
        self._size = size

    async def split(self, segments: Sequence[ExtractedSegment]) -> list[ExtractedSegment]:
        return [
            ExtractedSegment(s.text[i : i + self._size], s.locator, s.kind)
            for s in segments
            for i in range(0, len(s.text), self._size)
        ]


class FakeLoader:
    def __init__(self, media_type, segments: list[ExtractedSegment]) -> None:
        self.media_type = media_type
        self.segments = segments
        self.calls = 0

    async def load(self, content: bytes, filename: str) -> list[ExtractedSegment]:
        self.calls += 1
        return self.segments


class InMemoryDocuments:
    def __init__(self) -> None:
        self.docs: dict[UUID, Document] = {}
        self.chunks: dict[UUID, list[Chunk]] = {}

    async def find_by_source(self, space_id, source):
        return next(
            (d for d in self.docs.values() if d.space_id == space_id and d.source == source), None
        )

    async def get(self, document_id):
        return self.docs.get(document_id)

    async def save_with_chunks(self, document, chunks):
        document.chunks_count = len(chunks)
        self.docs[document.id] = document
        self.chunks[document.id] = list(chunks)
        return document

    async def delete(self, document_id):
        self.chunks.pop(document_id, None)
        return self.docs.pop(document_id, None) is not None

    async def list_for_spaces(self, space_ids, *, limit, offset):
        visible = [d for d in self.docs.values() if d.space_id in space_ids]
        visible.sort(key=lambda d: d.updated_at, reverse=True)
        return visible[offset : offset + limit]


class InMemorySearcher:
    def __init__(self, documents: InMemoryDocuments) -> None:
        self._documents = documents

    async def search(
        self,
        query_text: str,
        query_embedding: Sequence[float],
        space_ids: Collection[int],
        limit: int,
        document_id: UUID | None = None,
    ) -> list[SearchHit]:
        scored = []
        for doc_id, chunks in self._documents.chunks.items():
            doc = self._documents.docs[doc_id]
            if doc.space_id not in space_ids or (document_id and doc_id != document_id):
                continue
            for c in chunks:
                score = sum(a * b for a, b in zip(query_embedding, c.embedding, strict=True))
                scored.append((score, doc, c))
        scored.sort(key=lambda t: t[0], reverse=True)
        return [
            SearchHit(
                chunk_id=i,
                source=doc.source,
                space_id=doc.space_id,
                locator=c.locator,
                kind=c.kind,
                content=c.content,
                rrf_score=score,
                dense_rank=i + 1,
                sparse_rank=None,
                document_id=doc.id,
            )
            for i, (score, doc, c) in enumerate(scored[:limit])
        ]


class ScoreReranker:
    """Score = proportion des mots de la question présents dans le passage."""

    async def rerank(self, question: str, hits: Sequence[SearchHit], top_k: int):
        words = set(re.findall(r"\w+", question.lower()))
        scored = [
            replace(
                h,
                rerank_score=len(words & set(re.findall(r"\w+", h.content.lower())))
                / max(len(words), 1),
            )
            for h in hits
        ]
        return sorted(scored, key=lambda h: h.rerank_score, reverse=True)[:top_k]


class FakeLLM:
    """`delay` : pause entre deux morceaux du flux ; `error` : levée en plein flux."""

    def __init__(
        self, answer: str = "", *, delay: float = 0.0, error: Exception | None = None
    ) -> None:
        self.answer = answer
        self.prompts: list[tuple[str, str]] = []
        self.delay = delay
        self.error = error

    async def complete(self, system: str, user: str) -> str:
        self.prompts.append((system, user))
        return self.answer

    async def stream(self, system: str, user: str):
        import asyncio

        self.prompts.append((system, user))
        for i, word in enumerate(self.answer.split(" ")):
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.error is not None and i == 1:
                raise self.error
            yield word if i == 0 else " " + word


class InMemoryConversations:
    """Mêmes règles que ConversationRepository (idempotence, versions, pierres tombales)."""

    def __init__(self) -> None:
        self.convs: dict[UUID, Conversation] = {}
        self.msgs: dict[UUID, Message] = {}
        self._v = 0

    def _bump(self) -> int:
        self._v += 1
        return self._v

    def _touch(self, cid):
        c = self.convs[cid]
        c.updated_at, c.version = datetime.now(UTC), self._bump()

    async def ensure(self, cid, owner, title):
        if cid not in self.convs:
            self.convs[cid] = Conversation(
                id=cid, owner_id=owner, title=title, version=self._bump()
            )
        return replace(self.convs[cid])

    async def get(self, cid):
        c = self.convs.get(cid)
        return replace(c) if c else None

    async def list_for(self, owner, *, saved_only, limit, offset):
        items = [
            c
            for c in self.convs.values()
            if c.owner_id == owner and not c.deleted and (c.saved or not saved_only)
        ]
        items.sort(key=lambda c: c.updated_at, reverse=True)
        return [replace(c) for c in items[offset : offset + limit]]

    async def update(self, cid, *, title=None, saved=None, reset_context=False):
        c = self.convs.get(cid)
        if c is None or c.deleted:
            return None
        c.title = title if title is not None else c.title
        c.saved = saved if saved is not None else c.saved
        if reset_context:
            c.context_from = datetime.now(UTC)
        self._touch(cid)
        return replace(c)

    async def delete(self, cid):
        for mid in [m.id for m in self.msgs.values() if m.conversation_id == cid]:
            del self.msgs[mid]
        c = self.convs[cid]
        c.deleted, c.title, c.saved = True, "", False
        self._touch(cid)

    async def add_question(self, message):
        if message.id not in self.msgs:
            message.version = self._bump()
            self.msgs[message.id] = replace(message)
            self._touch(message.conversation_id)
        return replace(self.msgs[message.id])

    async def get_message(self, mid):
        m = self.msgs.get(mid)
        return replace(m) if m else None

    async def reply_to(self, qid):
        m = next((m for m in self.msgs.values() if m.reply_to == qid), None)
        return replace(m) if m else None

    async def claim_reply(self, question):
        existing = await self.reply_to(question.id)
        if existing:
            return existing, False
        reply = Message(
            conversation_id=question.conversation_id,
            owner_id=question.owner_id,
            role=Role.ASSISTANT,
            content="",
            status=MessageStatus.GENERATING,
            reply_to=question.id,
            version=self._bump(),
        )
        self.msgs[reply.id] = reply
        self._touch(question.conversation_id)
        return replace(reply), True

    async def restart_reply(self, rid):
        m = self.msgs.get(rid)
        if m is None:
            return None
        m.status, m.content, m.refused, m.citations, m.version = (
            MessageStatus.GENERATING,
            "",
            False,
            (),
            self._bump(),
        )
        return replace(m)

    async def finish_reply(self, rid, *, content, status, refused, citations):
        m = self.msgs.get(rid)
        if m is None:
            return None
        m.content, m.status, m.refused, m.citations = content, status, refused, tuple(citations)
        m.version = self._bump()
        self._touch(m.conversation_id)
        return replace(m)

    async def history(self, cid, *, before, since, exchanges):
        pairs = []
        for q in sorted(self.msgs.values(), key=lambda m: m.created_at):
            if q.conversation_id != cid or q.role is not Role.USER or q.created_at >= before:
                continue
            if since is not None and q.created_at < since:
                continue
            a = next((m for m in self.msgs.values() if m.reply_to == q.id), None)
            if a and a.status is MessageStatus.COMPLETE and not a.refused:
                pairs.append((q.content, a.content))
        return pairs[-exchanges:] if exchanges > 0 else []

    async def messages(self, cid, *, limit, offset):
        items = sorted(
            (m for m in self.msgs.values() if m.conversation_id == cid),
            key=lambda m: (m.created_at, m.role is Role.ASSISTANT),
        )
        return [replace(m) for m in items[offset : offset + limit]]

    async def changes(self, owner, since, limit):
        items = sorted(
            [
                *(c for c in self.convs.values() if c.owner_id == owner and c.version > since),
                *(m for m in self.msgs.values() if m.owner_id == owner and m.version > since),
            ],
            key=lambda x: x.version,
        )
        more = len(items) > limit
        items = items[:limit]
        return Changes(
            tuple(replace(x) for x in items if isinstance(x, Conversation)),
            tuple(replace(x) for x in items if isinstance(x, Message)),
            items[-1].version if items else since,
            more,
        )


class InMemoryJobs:
    def __init__(self) -> None:
        self.jobs: dict[UUID, IngestionJob] = {}

    async def add(self, job):
        self.jobs[job.id] = replace(job)

    async def get(self, job_id):
        job = self.jobs.get(job_id)
        return replace(job, content=None) if job else None

    async def claim_next(self, stale_after_seconds, max_attempts):
        for job in sorted(self.jobs.values(), key=lambda j: j.created_at):
            if job.status is JobStatus.PENDING:
                job.status = JobStatus.RUNNING
                job.attempts += 1
                return replace(job)
        return None

    async def mark_succeeded(self, job_id, document_id, result: dict[str, Any]):
        job = self.jobs[job_id]
        job.status, job.document_id, job.result, job.content = (
            JobStatus.SUCCEEDED,
            document_id,
            result,
            None,
        )

    async def mark_failed(self, job_id, error, *, retry):
        job = self.jobs[job_id]
        job.error = error
        if retry:
            job.status = JobStatus.PENDING
        else:
            job.status, job.content = JobStatus.FAILED, None


class FakeRights:
    """Backend SJDOC simulé : droits par `sub`. Compte les appels (cache)."""

    def __init__(self, by_user: dict[str, tuple[set[int], set[int]]] | None = None) -> None:
        self.by_user = by_user or {}
        self.calls = 0
        self.error: Exception | None = None

    async def rights(self, token: str):
        import jwt

        from app.core.errors import AuthenticationError
        from app.core.security import Rights

        self.calls += 1
        if self.error is not None:
            raise self.error
        sub = jwt.decode(token, options={"verify_signature": False})["sub"]
        if sub not in self.by_user:
            raise AuthenticationError("inconnu de SJDOC")
        readable, writable, *common = self.by_user[sub]
        return Rights(frozenset(readable), frozenset(writable), bool(common and common[0]))
