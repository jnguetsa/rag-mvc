"""VUES : ce que l'API reçoit et renvoie (JSON). Aucune logique métier ici :
uniquement la forme des données et leur présentation à partir des modèles."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.answer import Answer
from app.models.conversation import Changes, Conversation, Message
from app.models.document import Document
from app.models.job import IngestionJob, JobStatus
from app.models.search import SearchHit

# Doublons volontaires des limites des services : une vue ne doit pas importer un
# service. Le service revérifie de toute façon (défense en profondeur).
MAX_QUESTION_LENGTH = 2000
MAX_TOP_K = 20
MAX_PAGE_SIZE = 200


# --- Requêtes ------------------------------------------------------------------
class QuestionIn(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_LENGTH)
    top_k: int | None = Field(default=None, ge=1, le=MAX_TOP_K)
    # Restreindre à certains de SES espaces (intersection avec ses droits SJDOC, jamais plus).
    # 0 = corpus commun (documents publics).
    space_ids: list[Annotated[int, Field(ge=0)]] | None = Field(default=None, max_length=100)
    # « Poser une question sur ce document » : il doit être lisible par l'utilisateur.
    document_id: UUID | None = None
    language: Literal["fr", "en"] = "fr"


class MessageIn(QuestionIn):
    """Question dans une conversation. `id` est généré par le client (UUID) : renvoyer
    la même question après une coupure ne crée ni doublon ni seconde réponse."""

    id: UUID


class ConversationPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=80)
    saved: bool | None = None
    reset_context: bool = False  # « Réinitialiser le contexte » : oublie les échanges passés


# --- Réponses ------------------------------------------------------------------
class DocumentView(BaseModel):
    id: UUID
    source: str
    media_type: str
    space_id: int  # 0 = corpus commun
    public: bool
    file_url: str
    chunks_count: int
    size_bytes: int | None
    updated_at: datetime

    @classmethod
    def render(cls, d: Document) -> "DocumentView":
        return cls(
            id=d.id,
            source=d.source,
            media_type=d.media_type.value,
            space_id=d.space_id,
            public=d.space_id == 0,
            file_url=(
                f"/api/v1/public/documents/{d.id}/file"
                if d.space_id == 0
                else f"/api/v1/documents/{d.id}/file"
            ),
            chunks_count=d.chunks_count,
            size_bytes=d.metadata.get("size_bytes"),
            updated_at=d.updated_at,
        )


class JobView(BaseModel):
    id: UUID
    status: JobStatus
    filename: str
    space_id: int
    document_id: UUID | None
    result: dict[str, Any]
    error: str | None
    attempts: int
    created_at: datetime
    finished_at: datetime | None

    @classmethod
    def render(cls, j: IngestionJob) -> "JobView":
        return cls(
            id=j.id,
            status=j.status,
            filename=j.filename,
            space_id=j.space_id,
            document_id=j.document_id,
            result=j.result,
            error=j.error,
            attempts=j.attempts,
            created_at=j.created_at,
            finished_at=j.finished_at,
        )


class PassageView(BaseModel):
    source: str
    location: str
    page: int | None
    section: str | None
    kind: str
    content: str
    rrf_score: float
    rerank_score: float | None

    @classmethod
    def render(cls, h: SearchHit) -> "PassageView":
        return cls(
            source=h.source,
            location=h.locator.label(),
            page=h.locator.page,
            section=h.locator.section,
            kind=h.kind.value,
            content=h.content,
            rrf_score=h.rrf_score,
            rerank_score=h.rerank_score,
        )


class CitationView(BaseModel):
    source: str
    location: str
    label: str
    page: int | None = None  # visualiseur : ouvrir le fichier à cette page
    section: str | None = None
    document_id: UUID | None = None
    space_id: int | None = None


class AnswerView(BaseModel):
    answer: str
    refused: bool
    citations: list[CitationView]
    passages: list[PassageView] | None = None

    @classmethod
    def render(cls, a: Answer, *, include_passages: bool) -> "AnswerView":
        return cls(
            answer=a.text,
            refused=a.refused,
            citations=[
                CitationView(
                    source=c.source,
                    location=c.locator.label(),
                    label=c.label,
                    page=c.locator.page,
                    section=c.locator.section,
                    document_id=c.document_id,
                    space_id=c.space_id,
                )
                for c in a.citations
            ],
            passages=[PassageView.render(h) for h in a.hits] if include_passages else None,
        )


class MessageView(BaseModel):
    id: UUID
    conversation_id: UUID
    role: str
    reply_to: UUID | None
    content: str
    # complete | generating | stopped | failed
    status: str
    refused: bool
    citations: list[CitationView]
    created_at: datetime
    version: int

    @classmethod
    def render(cls, m: Message) -> "MessageView":
        return cls(
            id=m.id,
            conversation_id=m.conversation_id,
            role=m.role.value,
            reply_to=m.reply_to,
            content=m.content,
            status=m.status.value,
            refused=m.refused,
            citations=[CitationView(**c) for c in m.citations],
            created_at=m.created_at,
            version=m.version,
        )


class ConversationView(BaseModel):
    id: UUID
    title: str
    saved: bool
    context_reset_at: datetime | None
    deleted: bool  # true : à effacer sur l'appareil (synchronisation)
    created_at: datetime
    updated_at: datetime
    version: int

    @classmethod
    def render(cls, c: Conversation) -> "ConversationView":
        return cls(
            id=c.id,
            title=c.title,
            saved=c.saved,
            context_reset_at=c.context_from,
            deleted=c.deleted,
            created_at=c.created_at,
            updated_at=c.updated_at,
            version=c.version,
        )


class SyncView(BaseModel):
    conversations: list[ConversationView]
    messages: list[MessageView]
    cursor: int  # à renvoyer comme `since` la prochaine fois
    has_more: bool  # true : rappeler tout de suite avec le nouveau curseur

    @classmethod
    def render(cls, ch: Changes) -> "SyncView":
        return cls(
            conversations=[ConversationView.render(c) for c in ch.conversations],
            messages=[MessageView.render(m) for m in ch.messages],
            cursor=ch.cursor,
            has_more=ch.has_more,
        )


# Type MIME des fichiers d'origine (téléchargement, visualiseur).
MIME = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "doc": "application/msword",
    "markdown": "text/markdown; charset=utf-8",
    "text": "text/plain; charset=utf-8",
    "html": "text/plain; charset=utf-8",  # jamais servi en text/html : pas de XSS
    "image": "application/octet-stream",
}
IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".bmp": "image/bmp",
}


def mime_of(d: Document) -> str:
    if d.media_type.value == "image":
        suffix = "." + d.source.rsplit(".", 1)[-1].lower() if "." in d.source else ""
        return IMAGE_MIME.get(suffix, "application/octet-stream")
    return MIME.get(d.media_type.value, "application/octet-stream")


class ErrorView(BaseModel):
    error: str
    detail: str
