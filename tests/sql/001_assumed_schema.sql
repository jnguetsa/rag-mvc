-- ⚠️ CE N'EST PAS VOTRE MIGRATION 001.
-- Je n'ai pas eu accès à votre 001_rag_schema.sql. Ce fichier décrit le schéma MINIMAL
-- que le code suppose ; il sert aux tests d'intégration (tests/test_pg_integration.py). Comparez-le avec votre 001 :
-- toute différence (noms de colonnes, ON DELETE CASCADE, dimension du vecteur, colonne
-- tsvector existante) doit être corrigée dans 002 AVANT de l'appliquer.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS rag_documents (
    id           uuid PRIMARY KEY,
    space_id     uuid,                       -- NULL = corpus commun
    source       text NOT NULL,
    content_hash text NOT NULL,
    metadata     jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS rag_chunks (
    id          bigserial PRIMARY KEY,
    document_id uuid NOT NULL REFERENCES rag_documents(id) ON DELETE CASCADE,
    space_id    uuid,
    chunk_index int  NOT NULL,
    page        int,
    content     text NOT NULL,
    embedding   vector(384) NOT NULL
);
