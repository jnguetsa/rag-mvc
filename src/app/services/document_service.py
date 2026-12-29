"""Service Documents : ingestion (fichier -> index), liste, suppression."""

import hashlib
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from uuid import UUID

from app.core.errors import (
    ConflictError,
    EmptyDocumentError,
    FileTooLargeError,
    ForbiddenError,
    InvalidInputError,
    NotFoundError,
)
from app.models.chunk import Chunk
from app.models.document import Document
from app.models.media_type import MediaType
from app.models.principal import Principal
from app.services.extraction.loader_registry import LoaderRegistry
from app.services.extraction.media_detector import detect_media_type
from app.services.interfaces import DocumentStore, Embedder, FileStore, TextSplitter
from app.services.text.ligature_repair import repair_segments

MAX_SOURCE_LENGTH = 512
MAX_PAGE_SIZE = 200


@dataclass(frozen=True, slots=True)
class IngestResult:
    document: Document
    chunks_count: int
    skipped: bool  # True : fichier identique déjà indexé, rien n'a été recalculé


def normalize_source(filename: str) -> str:
    """Nom logique du document : chemin relatif, sans '..', séparateurs '/'.
    Les caractères de contrôle sont refusés : le nom finit dans le prompt du LLM
    (attribut source) et dans les journaux."""
    filename = unicodedata.normalize("NFC", filename.replace("\\", "/").strip())
    if any(unicodedata.category(c).startswith("C") for c in filename):
        raise InvalidInputError("Nom de fichier invalide (caractères de contrôle).")
    parts = [p for p in PurePosixPath(filename).parts if p not in ("/", ".")]
    if not parts or ".." in parts:
        raise InvalidInputError("Nom de fichier invalide.")
    source = "/".join(parts)
    if len(source) > MAX_SOURCE_LENGTH:
        raise InvalidInputError(f"Nom de fichier trop long (maximum {MAX_SOURCE_LENGTH}).")
    return source


class DocumentService:
    """Idempotent : si le contenu (SHA-256) ET la version du pipeline n'ont pas changé,
    rien n'est recalculé. La version du pipeline (modèle d'embedding, taille des
    chunks...) fait partie de la clé : sinon, changer CHUNK_TOKENS ne réindexerait
    jamais les documents déjà présents."""

    def __init__(
        self,
        loaders: LoaderRegistry,
        splitter: TextSplitter,
        embedder: Embedder,
        documents: DocumentStore,
        files: FileStore,
        *,
        max_bytes: int,
        pipeline_version: str,
        batch_size: int = 64,
    ) -> None:
        self._loaders = loaders
        self._splitter = splitter
        self._embedder = embedder
        self._documents = documents
        self._files = files
        self.max_bytes = max_bytes
        self._pipeline_version = pipeline_version
        self._batch_size = batch_size

    # --- Contrôles rapides (avant extraction et avant mise en file d'attente) -------
    def check_upload(
        self, principal: Principal, content: bytes, filename: str, space_id: int
    ) -> tuple[str, MediaType]:
        if not principal.can_write(space_id):
            raise ForbiddenError("Écriture interdite dans cet espace.")
        if not content:
            raise EmptyDocumentError("Le fichier est vide.")
        if len(content) > self.max_bytes:
            raise FileTooLargeError(
                f"Fichier trop volumineux (maximum {self.max_bytes // (1024 * 1024)} Mo)."
            )
        source = normalize_source(filename)
        return source, detect_media_type(source, content[:1024])

    # --- Ingestion -----------------------------------------------------------------
    async def ingest_as(
        self,
        principal: Principal,
        content: bytes,
        filename: str,
        *,
        space_id: int,
        replace: bool = False,
    ) -> IngestResult:
        """Ingestion synchrone AVEC contrôle des droits (scripts en ligne de commande)."""
        self.check_upload(principal, content, filename, space_id)
        return await self.ingest(
            content, filename, space_id=space_id, replace=replace, uploaded_by=principal.user_id
        )

    async def ingest(
        self,
        content: bytes,
        filename: str,
        *,
        space_id: int,
        replace: bool,
        uploaded_by: str,
    ) -> IngestResult:
        """SANS contrôle des droits : appelé par le worker pour un job déjà autorisé
        au moment de sa soumission."""
        if not content:
            raise EmptyDocumentError("Le fichier est vide.")
        source = normalize_source(filename)
        media_type = detect_media_type(source, content[:1024])
        content_hash = hashlib.sha256(content).hexdigest()

        existing = await self._documents.find_by_source(space_id, source)
        if existing is not None:
            unchanged = existing.content_hash == content_hash
            if unchanged and existing.pipeline_version == self._pipeline_version:
                if await self._files.locate(existing.id) is None:
                    # Document indexé avant le stockage des fichiers : on le complète.
                    await self._files.put(existing.id, content)
                return IngestResult(existing, existing.chunks_count, skipped=True)
            # Deux personnes qui déposent chacune "rapport.pdf" dans le même espace :
            # sans ce contrôle, la seconde écrase silencieusement la première.
            if not unchanged and not replace:
                raise ConflictError(
                    f"Un document nommé « {source} » existe déjà avec un contenu différent. "
                    "Renommez le fichier ou demandez le remplacement (replace=true)."
                )

        loader = self._loaders.for_media_type(media_type)
        segments = [s for s in await loader.load(content, source) if s.text.strip()]
        segments = repair_segments(segments)

        pieces = [p for p in await self._splitter.split(segments) if p.text.strip()]
        if not pieces:
            raise EmptyDocumentError("Aucun texte exploitable n'a pu être extrait.")

        vectors = await self._embed_in_batches([p.text for p in pieces])

        document = Document(
            source=source,
            media_type=media_type,
            content_hash=content_hash,
            space_id=space_id,
            metadata={
                "size_bytes": len(content),
                "pipeline_version": self._pipeline_version,
                "uploaded_by": uploaded_by,
            },
        )
        if existing is not None:
            document.id = existing.id  # mise à jour du même document

        chunks = [
            Chunk(
                document_id=document.id,
                space_id=document.space_id,
                index=i,
                content=piece.text,
                locator=piece.locator,
                kind=piece.kind,
                embedding=tuple(vector),
            )
            for i, (piece, vector) in enumerate(zip(pieces, vectors, strict=True))
        ]
        # Fichier AVANT la base : si la base échoue, le fichier orphelin sera écrasé
        # au prochain dépôt (même id) ; l'inverse donnerait un document sans fichier.
        await self._files.put(document.id, content)
        saved = await self._documents.save_with_chunks(document, chunks)
        return IngestResult(saved, len(chunks), skipped=False)

    async def _embed_in_batches(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            vectors.extend(
                await self._embedder.embed_documents(texts[start : start + self._batch_size])
            )
        return vectors

    # --- Consultation et suppression ---------------------------------------------------
    async def list_visible(
        self, principal: Principal, *, limit: int = 50, offset: int = 0
    ) -> list[Document]:
        if not principal.readable:
            return []
        return await self._documents.list_for_spaces(
            principal.readable,
            limit=max(1, min(limit, MAX_PAGE_SIZE)),
            offset=max(0, offset),
        )

    async def delete(self, principal: Principal, document_id: UUID) -> None:
        document = await self._documents.get(document_id)
        # Un document invisible pour l'utilisateur est traité comme inexistant
        # (on ne révèle pas l'existence des documents des autres espaces).
        if document is None or not principal.can_read(document.space_id):
            raise NotFoundError("Document introuvable.")
        if not principal.can_write(document.space_id):
            raise ForbiddenError("Suppression interdite pour ce document.")
        await self._documents.delete(document.id)
        await self._files.delete(document.id)

    async def readable_document(self, principal: Principal, document_id: UUID) -> Document:
        """Le document, s'il est lisible par cet utilisateur (sinon : introuvable)."""
        document = await self._documents.get(document_id)
        if document is None or not principal.can_read(document.space_id):
            raise NotFoundError("Document introuvable.")
        return document

    async def file_for(self, principal: Principal, document_id: UUID) -> tuple[Document, Path]:
        """Fichier d'origine à télécharger ou afficher (visualiseur)."""
        document = await self.readable_document(principal, document_id)
        path = await self._files.locate(document.id)
        if path is None:
            # Document indexé avant la conservation des fichiers : il faut le redéposer.
            raise NotFoundError("Le fichier d'origine n'est pas disponible. Redéposez le document.")
        return document, path
