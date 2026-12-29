-- 005 : corpus commun, filtre par document, conversations synchronisées.
--
-- 1. space_id = 0 désigne le CORPUS COMMUN (documents publics, lisibles sans compte).
--    Les espaces SJDOC restent des entiers > 0.
-- 2. rag_search v4 : renvoie document_id (pour ouvrir le fichier cité) et accepte un
--    filtre facultatif sur UN document (« poser une question sur ce document »).
-- 3. Conversations et messages stockés côté serveur, synchronisés par curseur
--    (colonne version, alimentée par une séquence commune).
BEGIN;

-- 1. Corpus commun -------------------------------------------------------------------
ALTER TABLE rag_documents      DROP CONSTRAINT rag_documents_space_id_check;
ALTER TABLE rag_chunks         DROP CONSTRAINT rag_chunks_space_id_check;
ALTER TABLE rag_ingestion_jobs DROP CONSTRAINT rag_ingestion_jobs_space_id_check;
ALTER TABLE rag_documents      ADD CONSTRAINT rag_documents_space_id_check      CHECK (space_id >= 0);
ALTER TABLE rag_chunks         ADD CONSTRAINT rag_chunks_space_id_check         CHECK (space_id >= 0);
ALTER TABLE rag_ingestion_jobs ADD CONSTRAINT rag_ingestion_jobs_space_id_check CHECK (space_id >= 0);

-- 2. Recherche hybride v4 -------------------------------------------------------------
DROP FUNCTION IF EXISTS rag_search(text, vector, integer[], int, int);

CREATE FUNCTION rag_search(
    query_text      text,
    query_embedding vector,
    space_ids       integer[],
    match_count     int,
    rrf_k           int  DEFAULT 60,
    only_document   uuid DEFAULT NULL
)
RETURNS TABLE (
    chunk_id    bigint,
    document_id uuid,
    source      text,
    space_id    integer,
    page        int,
    section     text,
    kind        text,
    content     text,
    rrf_score   double precision,
    dense_rank  int,
    sparse_rank int
)
LANGUAGE sql STABLE
AS $$
WITH
dense AS (
    SELECT id, row_number() OVER () AS r
    FROM (
        SELECT c.id
        FROM rag_chunks c
        WHERE c.space_id = ANY(space_ids)
          AND (only_document IS NULL OR c.document_id = only_document)
        ORDER BY c.embedding <=> query_embedding
        LIMIT match_count * 2
    ) ranked
),
q AS (
    SELECT replace(websearch_to_tsquery('french', query_text)::text, ' & ', ' | ')::tsquery AS query
),
sparse AS (
    SELECT c.id, row_number() OVER (ORDER BY ts_rank_cd(c.content_tsv, q.query) DESC) AS r
    FROM rag_chunks c, q
    WHERE numnode(q.query) > 0
      AND c.content_tsv @@ q.query
      AND c.space_id = ANY(space_ids)
      AND (only_document IS NULL OR c.document_id = only_document)
    ORDER BY ts_rank_cd(c.content_tsv, q.query) DESC
    LIMIT match_count * 2
),
fused AS (
    SELECT COALESCE(d.id, s.id) AS id,
           COALESCE(1.0 / (rrf_k + d.r), 0) + COALESCE(1.0 / (rrf_k + s.r), 0) AS score,
           d.r::int AS dense_rank,
           s.r::int AS sparse_rank
    FROM dense d
    FULL OUTER JOIN sparse s ON s.id = d.id
)
SELECT c.id, c.document_id, doc.source, c.space_id, c.page, c.section, c.kind, c.content,
       f.score::double precision, f.dense_rank, f.sparse_rank
FROM fused f
JOIN rag_chunks c      ON c.id = f.id
JOIN rag_documents doc ON doc.id = c.document_id
ORDER BY f.score DESC, c.id
LIMIT match_count;
$$;

-- 3. Conversations ---------------------------------------------------------------------
-- Une seule séquence pour les deux tables : le client demande « tout ce qui a changé
-- depuis la version N » et reçoit conversations ET messages dans l'ordre.
CREATE SEQUENCE rag_sync_version;

CREATE TABLE rag_conversations (
    id           uuid PRIMARY KEY,               -- généré par le client (hors ligne possible)
    owner_id     text NOT NULL,                  -- sub du jeton SJDOC
    title        text NOT NULL DEFAULT '',
    saved        boolean NOT NULL DEFAULT false, -- ★ « Sauvegardées »
    context_from timestamptz,                    -- « Réinitialiser le contexte »
    deleted      boolean NOT NULL DEFAULT false, -- pierre tombale pour la synchronisation
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    version      bigint NOT NULL DEFAULT nextval('rag_sync_version')
);
CREATE INDEX rag_conversations_owner_version ON rag_conversations (owner_id, version);
CREATE INDEX rag_conversations_owner_updated ON rag_conversations (owner_id, updated_at DESC) WHERE NOT deleted;

CREATE TABLE rag_messages (
    id              uuid PRIMARY KEY,            -- question : id généré par le client (idempotence)
    conversation_id uuid NOT NULL REFERENCES rag_conversations (id) ON DELETE CASCADE,
    owner_id        text NOT NULL,
    role            text NOT NULL CHECK (role IN ('user', 'assistant')),
    reply_to        uuid REFERENCES rag_messages (id) ON DELETE CASCADE,
    content         text NOT NULL,
    status          text NOT NULL CHECK (status IN ('complete', 'generating', 'stopped', 'failed')),
    refused         boolean NOT NULL DEFAULT false,
    citations       jsonb NOT NULL DEFAULT '[]',
    options         jsonb NOT NULL DEFAULT '{}', -- espaces, document, langue de la question
    created_at      timestamptz NOT NULL DEFAULT now(),
    version         bigint NOT NULL DEFAULT nextval('rag_sync_version'),
    CHECK ((role = 'assistant') = (reply_to IS NOT NULL))
);
-- Une seule réponse par question, même si le client renvoie la question 3 fois.
CREATE UNIQUE INDEX rag_messages_one_reply ON rag_messages (reply_to) WHERE reply_to IS NOT NULL;
CREATE INDEX rag_messages_owner_version ON rag_messages (owner_id, version);
CREATE INDEX rag_messages_conversation ON rag_messages (conversation_id, created_at, id);

COMMIT;
