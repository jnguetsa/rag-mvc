"""Contrats (Protocol) entre les services et leurs collaborateurs.

En MVC classique, les services dépendent directement des classes concrètes. On garde
ces quelques Protocol pour une seule raison, pratique : pouvoir injecter des faux
(en mémoire) dans les tests, sans base, sans réseau, sans GPU."""

from collections.abc import AsyncIterator, Collection, Sequence
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from app.models.chunk import Chunk
from app.models.document import Document
from app.models.job import IngestionJob
from app.models.media_type import MediaType
from app.models.search import SearchHit
from app.models.segment import ExtractedSegment


# --- Extraction ---------------------------------------------------------------
class DocumentLoader(Protocol):
    """Octets d'un fichier -> segments de texte localisés. Un loader par format.
    Lève `ExtractionError` si le fichier est illisible."""

    media_type: MediaType

    async def load(self, content: bytes, filename: str) -> list[ExtractedSegment]: ...


class OcrEngine(Protocol):
    def extract_text(self, image: bytes) -> str:
        """Appel BLOQUANT (CPU) : à exécuter dans un thread. `image` : octets PNG."""
        ...


class ImageDescriber(Protocol):
    async def describe(self, image: bytes, mime_type: str) -> str: ...


# --- NLP ----------------------------------------------------------------------
class Embedder(Protocol):
    dimension: int

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


class Reranker(Protocol):
    async def rerank(
        self, question: str, hits: Sequence[SearchHit], top_k: int
    ) -> list[SearchHit]: ...


class TextSplitter(Protocol):
    async def split(self, segments: Sequence[ExtractedSegment]) -> list[ExtractedSegment]:
        """Chaque morceau garde le Locator et le SegmentKind de son segment d'origine."""
        ...


class LLMClient(Protocol):
    async def complete(self, system: str, user: str) -> str:
        """Lève `LLMUnavailableError` si le service est indisponible."""
        ...

    def stream(self, system: str, user: str) -> AsyncIterator[str]:
        """Les morceaux de la réponse au fil de la génération (LLMUnavailableError sinon)."""
        ...


class FileStore(Protocol):
    """Fichiers d'origine (pour le téléchargement et le visualiseur). Clé = id du document."""

    async def put(self, key: UUID, content: bytes) -> None: ...

    async def locate(self, key: UUID) -> Path | None: ...

    async def delete(self, key: UUID) -> None: ...


# --- Repositories (couche Modèle) -------------------------------------------------
class DocumentStore(Protocol):
    async def find_by_source(self, space_id: int, source: str) -> Document | None: ...

    async def get(self, document_id: UUID) -> Document | None: ...

    async def save_with_chunks(self, document: Document, chunks: Sequence[Chunk]) -> Document:
        """Enregistre le document et REMPLACE tous ses chunks, dans UNE transaction."""
        ...

    async def delete(self, document_id: UUID) -> bool: ...

    async def list_for_spaces(
        self, space_ids: Collection[int], *, limit: int, offset: int
    ) -> list[Document]: ...


class ChunkStore(Protocol):
    async def search(
        self,
        query_text: str,
        query_embedding: Sequence[float],
        space_ids: Collection[int],
        limit: int,
        document_id: UUID | None = None,
    ) -> list[SearchHit]:
        """Recherche hybride (vecteurs + plein texte, RRF), dans ces espaces SEULEMENT."""
        ...


class JobStore(Protocol):
    async def add(self, job: IngestionJob) -> None: ...

    async def get(self, job_id: UUID) -> IngestionJob | None: ...

    async def claim_next(
        self, stale_after_seconds: int, max_attempts: int
    ) -> IngestionJob | None: ...

    async def mark_succeeded(
        self, job_id: UUID, document_id: UUID, result: dict[str, Any]
    ) -> None: ...

    async def mark_failed(self, job_id: UUID, error: str, *, retry: bool) -> None: ...
