import hashlib

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Lit les variables d'environnement et le fichier .env (insensible à la casse :
    le champ `pg_connection` correspond à la variable PG_CONNECTION)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Base de données (votre format actuel : postgresql+psycopg://user:mdp@hote:5432/base)
    pg_connection: str
    pg_pool_max: int = 10

    # Fournisseur LLM
    groq_api_key: SecretStr
    llm_model: str = "openai/gpt-oss-120b"
    llm_timeout_seconds: float = 60.0
    vision_llm_model: str | None = None  # vide = pas de description d'images (OCR seul)

    # Authentification : jetons émis par le backend SJDOC (même secret, même émetteur)
    jwt_secret: SecretStr
    jwt_algorithm: str = "HS256"
    jwt_audience: str | None = None
    jwt_issuer: str = "sjdoc"

    # Droits : demandés au backend SJDOC (GET /sjdoc/rbac/me/espaces-lisibles)
    sjdoc_api_url: str  # ex. http://localhost:3000 (sans / final)
    sjdoc_timeout_seconds: float = 5.0
    rights_cache_seconds: float = 30.0  # 0 à 60 : délai maximal d'application d'un retrait

    # Embeddings et découpage (mêmes valeurs que votre config.py)
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    embedding_dimension: int = 384
    chunk_tokens: int = 110
    chunk_overlap: int = 20

    # Recherche
    use_reranker: bool = True
    reranker_model: str = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
    retrieve_k: int = 20
    top_k: int = 5
    min_rerank_score: float | None = None  # à calibrer avec scripts/run_evaluation.py

    # Fichiers
    max_upload_mb: int = 25
    ocr_languages: str = "fra+eng"
    ocr_min_chars: int = 20  # sous ce seuil, une page PDF est considérée comme scannée
    pdf_max_ocr_pages: int = 200
    enable_legacy_doc: bool = False  # .doc via LibreOffice (surface d'attaque : voir doc)
    soffice_path: str = "soffice"

    # Worker d'ingestion
    run_worker_in_api: bool = True  # False en production : lancer python -m app.worker_main à part
    worker_poll_seconds: float = 2.0

    # Fichiers d'origine (téléchargement, visualiseur) et accès sans compte
    storage_dir: str = "./data/files"
    public_downloads_per_hour: int = 100  # par adresse IP, sans compte ; 0 = pas de limite

    # Conversations
    memory_exchanges: int = 3  # échanges précédents fournis au LLM (0 = sans mémoire)

    cors_origins: list[str] = []

    @field_validator("jwt_secret")
    @classmethod
    def _secret_long_enough(cls, value: SecretStr) -> SecretStr:
        # HS256 avec un secret court se casse hors ligne à partir d'un seul jeton.
        if len(value.get_secret_value().encode()) < 32:
            raise ValueError("JWT_SECRET doit faire au moins 32 octets.")
        return value

    @field_validator("sjdoc_api_url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("SJDOC_API_URL doit commencer par http:// ou https://")
        return value.rstrip("/")

    @property
    def database_url(self) -> str:
        """psycopg attend `postgresql://` (le suffixe `+psycopg` est propre à SQLAlchemy)."""
        return self.pg_connection.replace("postgresql+psycopg://", "postgresql://", 1)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def pipeline_version(self) -> str:
        """Empreinte de tout ce qui change le contenu de l'index. Si elle change,
        les documents sont réindexés au prochain dépôt (voir DocumentService).
        Incrémentez LOADERS_VERSION quand vous modifiez un loader."""
        raw = "|".join(
            [LOADERS_VERSION, self.embedding_model, str(self.chunk_tokens), str(self.chunk_overlap)]
        )
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


LOADERS_VERSION = "2"
