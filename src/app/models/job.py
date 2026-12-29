from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(slots=True)
class IngestionJob:
    """Ingestion asynchrone d'un fichier. Un PDF scanné de 300 pages demande plusieurs
    minutes d'OCR : impossible de le faire pendant la requête HTTP (délais des proxys).

    `content` n'est chargé que par le worker (jamais renvoyé par l'API)."""

    filename: str
    owner_id: str
    space_id: int
    replace: bool
    status: JobStatus = JobStatus.PENDING
    content: bytes | None = None
    size_bytes: int = 0
    document_id: UUID | None = None
    result: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    attempts: int = 0
    id: UUID = field(default_factory=uuid4)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
