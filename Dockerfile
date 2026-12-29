FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    HF_HOME=/app/.cache/huggingface

# Tesseract (OCR). LibreOffice uniquement si ENABLE_LEGACY_DOC=true :
#   --build-arg WITH_LIBREOFFICE=1   (+ ~500 Mo d'image)
ARG WITH_LIBREOFFICE=0
# Sources Debian en HTTPS : le port 80 (HTTP) est bloqué ou instable sur certains réseaux
# (le build échouait avec « Connection failed … :80 » puis « Unable to locate package »).
# Acquire::Retries : nouveaux essais si la connexion coupe.
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
 && apt-get -o Acquire::Retries=5 update \
 && apt-get -o Acquire::Retries=5 install -y --no-install-recommends tesseract-ocr tesseract-ocr-fra tesseract-ocr-eng \
 && if [ "$WITH_LIBREOFFICE" = "1" ]; then \
        apt-get -o Acquire::Retries=5 install -y --no-install-recommends libreoffice-writer-nogui; fi \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# PyTorch CPU : évite de télécharger ~2 Go de CUDA inutiles sur un serveur sans GPU.
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir .

# /data/files (STORAGE_DIR) créé ICI avec le bon propriétaire : un volume Docker neuf reprend les
# droits du dossier de l'image ; sans cela il appartiendrait à root et l'utilisateur « app »
# ne pourrait pas y écrire les fichiers déposés.
RUN useradd --create-home --uid 10001 app \
 && mkdir -p /app/.cache /data/files \
 && chown -R app /app /data/files
USER app

# Télécharge les modèles au build (sinon : 1er démarrage lent et dépendant du réseau).
RUN python -c "from sentence_transformers import SentenceTransformer, CrossEncoder; \
SentenceTransformer('sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'); \
CrossEncoder('cross-encoder/mmarco-mMiniLMv2-L12-H384-v1')"

# Scripts (migrate.py lancé par docker-compose, ingest_folder.py…) et migrations SQL.
# Copiés en dernier : les modifier ne relance pas le téléchargement des modèles.
COPY --chown=app scripts ./scripts
COPY --chown=app migrations ./migrations

EXPOSE 8000
# UN seul worker uvicorn par conteneur : chaque worker charge ses propres modèles
# (≈ 1 Go de RAM). Pour monter en charge : plus de conteneurs, pas plus de workers.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
