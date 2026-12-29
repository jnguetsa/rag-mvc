from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from app.models.media_type import MediaType


@dataclass(slots=True)
class Document:
    """Un fichier indexé, rangé dans UN espace SJDOC (`space_id` = idEspace du backend)."""

    source: str
    media_type: MediaType
    content_hash: str
    space_id: int
    metadata: dict[str, Any] = field(default_factory=dict)
    id: UUID = field(default_factory=uuid4)
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    chunks_count: int = 0

    @property
    def pipeline_version(self) -> str | None:
        return self.metadata.get("pipeline_version")
