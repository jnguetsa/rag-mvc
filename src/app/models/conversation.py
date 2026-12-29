"""Conversations avec l'assistant, stockées côté serveur et synchronisées.

Les identifiants des conversations et des questions sont générés PAR LE CLIENT
(UUID) : une question tapée hors ligne garde son identifiant jusqu'à l'envoi, et un
renvoi après coupure réseau n'est traité qu'une fois (idempotence)."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4


def _now() -> datetime:
    return datetime.now(UTC)


class Role(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class MessageStatus(StrEnum):
    COMPLETE = "complete"  # réponse finie (éventuellement un refus sourcé)
    GENERATING = "generating"  # en cours de rédaction
    STOPPED = "stopped"  # arrêtée par l'utilisateur (texte partiel conservé)
    FAILED = "failed"  # échec (LLM indisponible...) : renvoyer la question relance


@dataclass(slots=True)
class Conversation:
    id: UUID
    owner_id: str
    title: str = ""
    saved: bool = False
    context_from: datetime | None = None  # « Réinitialiser le contexte »
    deleted: bool = False
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)
    version: int = 0


@dataclass(slots=True)
class Message:
    conversation_id: UUID
    owner_id: str
    role: Role
    content: str
    status: MessageStatus = MessageStatus.COMPLETE
    id: UUID = field(default_factory=uuid4)
    reply_to: UUID | None = None
    refused: bool = False
    citations: tuple[dict[str, Any], ...] = ()
    options: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=_now)
    version: int = 0


@dataclass(frozen=True, slots=True)
class Changes:
    """Réponse de la synchronisation : tout ce qui a changé après `since`."""

    conversations: tuple[Conversation, ...]
    messages: tuple[Message, ...]
    cursor: int  # à renvoyer comme `since` la fois suivante
    has_more: bool


@dataclass(frozen=True, slots=True)
class ChatEvent:
    """Un événement du flux de réponse (SSE).
    kind : start | token | done | error | ping."""

    kind: str
    seq: int = 0
    text: str | None = None
    message: Message | None = None
    error: str | None = None
    detail: str | None = None
