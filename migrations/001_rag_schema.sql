-- 001 : schéma de départ (documents + chunks vectorisés).
-- Les migrations suivantes le font évoluer : 002 (formats, plein texte, recherche hybride),
-- 003 (file d'ingestion), 004 (espaces SJDOC en entier), 005 (corpus commun, conversations).
-- Idempotente (IF NOT EXISTS) : sans effet sur une base qui a déjà ces tables.
BEGIN;

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS rag_documents (
    id           uuid PRIMARY KEY,
    space_id     uuid,                                  -- passe en integer (idEspace SJDOC) en 004
    source       text NOT NULL,                         -- nom du fichier déposé
    content_hash text NOT NULL,                         -- empreinte du contenu : dépôt identique ignoré
    metadata     jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS rag_chunks (
    id          bigserial PRIMARY KEY,
    document_id uuid NOT NULL REFERENCES rag_documents(id) ON DELETE CASCADE,
    space_id    uuid,                                   -- copie de celle du document : filtre sans jointure
    chunk_index int NOT NULL,
    content     text NOT NULL,
    embedding   vector(384) NOT NULL                    -- EMBEDDING_DIMENSION (MiniLM multilingue)
);

COMMIT;
