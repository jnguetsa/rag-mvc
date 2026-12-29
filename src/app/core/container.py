"""Assemblage : le SEUL endroit où l'on instancie repositories et services,
et où on les injecte les uns dans les autres (injection par constructeur)."""

import logging
from dataclasses import dataclass, field

import httpx
from psycopg_pool import AsyncConnectionPool

from app.core.config import Settings
from app.core.database import create_pool
from app.core.rate_limit import IpRateLimiter
from app.core.security import AccessResolver, JwtAuthenticator
from app.core.sjdoc_rights import SjdocRightsClient
from app.repositories.chunk_repository import ChunkRepository
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.document_repository import DocumentRepository
from app.repositories.file_storage import LocalFileStorage
from app.repositories.job_repository import JobRepository
from app.services.answer_service import AnswerService
from app.services.conversation_service import ConversationService
from app.services.document_service import DocumentService
from app.services.extraction.doc_loader import LegacyDocLoader
from app.services.extraction.docx_loader import DocxLoader
from app.services.extraction.html_loader import HtmlLoader
from app.services.extraction.image_loader import ImageLoader
from app.services.extraction.loader_registry import LoaderRegistry
from app.services.extraction.markdown_loader import MarkdownLoader
from app.services.extraction.pdf_loader import PdfLoader
from app.services.extraction.tesseract_ocr import TesseractOcr
from app.services.extraction.text_loader import TextLoader
from app.services.generation_hub import GenerationHub
from app.services.job_service import JobService
from app.services.llm.groq_llm import GroqLLM
from app.services.llm.groq_vision import GroqVisionDescriber
from app.services.nlp.embedder import SentenceTransformerEmbedder
from app.services.nlp.reranker import CrossEncoderReranker
from app.services.nlp.token_splitter import TokenTextSplitter
from app.services.search_service import SearchService
from app.services.worker import IngestionWorker

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class Container:
    """Ce que les contrôleurs reçoivent (via core/dependencies.py)."""

    settings: Settings
    pool: AsyncConnectionPool
    access: AccessResolver
    documents: DocumentService
    jobs: JobService
    search: SearchService
    answers: AnswerService
    conversations: ConversationService
    public_downloads: IpRateLimiter
    hub: GenerationHub | None = None
    _closables: list = field(default_factory=list)
    _worker: IngestionWorker | None = None

    @property
    def max_upload_bytes(self) -> int:
        return self.documents.max_bytes

    async def check_database(self) -> bool:
        try:
            async with self.pool.connection(timeout=2) as conn:
                await conn.execute("SELECT 1")
            return True
        except Exception:
            logger.warning("Base de données injoignable", exc_info=True)
            return False

    def start_worker(self) -> None:
        self._worker = IngestionWorker(self.jobs, poll_seconds=self.settings.worker_poll_seconds)
        self._worker.start()

    async def close(self) -> None:
        if self._worker is not None:
            await self._worker.stop()
        if self.hub is not None:
            await self.hub.shutdown()  # réponses en cours : enregistrées comme « arrêtées »
        for closable in self._closables:
            await closable.aclose()
        await self.pool.close()


async def build_container(settings: Settings) -> Container:
    # --- NLP (chargement des modèles : plusieurs secondes, une seule fois)
    embedder = SentenceTransformerEmbedder(settings.embedding_model)
    if embedder.dimension != settings.embedding_dimension:
        raise RuntimeError(
            f"Le modèle produit des vecteurs de dimension {embedder.dimension}, "
            f"mais EMBEDDING_DIMENSION={settings.embedding_dimension} "
            "(la colonne vector(n) de la base doit correspondre)."
        )
    splitter = TokenTextSplitter(
        settings.embedding_model, settings.chunk_tokens, settings.chunk_overlap
    )
    reranker = CrossEncoderReranker(settings.reranker_model) if settings.use_reranker else None

    # --- Extraction (un loader par format)
    ocr = TesseractOcr(settings.ocr_languages)
    describer = (
        GroqVisionDescriber(settings.vision_llm_model, settings.groq_api_key)
        if settings.vision_llm_model
        else None
    )
    docx_loader = DocxLoader()
    loader_list = [
        PdfLoader(
            ocr, ocr_min_chars=settings.ocr_min_chars, max_ocr_pages=settings.pdf_max_ocr_pages
        ),
        docx_loader,
        MarkdownLoader(),
        TextLoader(),
        HtmlLoader(),
        ImageLoader(ocr, describer),
    ]
    if settings.enable_legacy_doc:
        loader_list.append(LegacyDocLoader(docx_loader, settings.soffice_path))

    # --- Modèle (repositories)
    pool = create_pool(settings.database_url, max_size=settings.pg_pool_max)
    await pool.open(wait=True, timeout=30)

    # --- Services
    documents = DocumentService(
        LoaderRegistry(loader_list),
        splitter,
        embedder,
        DocumentRepository(pool),
        LocalFileStorage(settings.storage_dir),
        max_bytes=settings.max_upload_bytes,
        pipeline_version=settings.pipeline_version,
    )
    search = SearchService(
        embedder,
        ChunkRepository(pool),
        reranker,
        retrieve_k=settings.retrieve_k,
        top_k=settings.top_k,
        min_rerank_score=settings.min_rerank_score,
    )
    llm = GroqLLM(settings.llm_model, settings.groq_api_key, timeout=settings.llm_timeout_seconds)
    sjdoc_http = httpx.AsyncClient(
        base_url=settings.sjdoc_api_url,
        timeout=settings.sjdoc_timeout_seconds,
        follow_redirects=False,  # le jeton ne doit pas suivre une redirection vers ailleurs
    )
    access = AccessResolver(
        JwtAuthenticator(
            settings.jwt_secret.get_secret_value(),
            settings.jwt_algorithm,
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
        ),
        SjdocRightsClient(sjdoc_http),
        ttl_seconds=settings.rights_cache_seconds,
    )

    answers = AnswerService(search, llm)
    hub = GenerationHub()
    return Container(
        settings=settings,
        pool=pool,
        access=access,
        documents=documents,
        jobs=JobService(JobRepository(pool), documents),
        search=search,
        answers=answers,
        conversations=ConversationService(
            ConversationRepository(pool),
            answers,
            documents,
            hub,
            memory_exchanges=settings.memory_exchanges,
        ),
        public_downloads=IpRateLimiter(settings.public_downloads_per_hour),
        hub=hub,
        _closables=[c for c in (llm, describer, sjdoc_http) if c is not None],
    )
