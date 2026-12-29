-- 002 : multi-formats (Word, Markdown, HTML, images...) + rag_search v2.
-- Idempotente (IF NOT EXISTS) : peut être rejouée sans dommage.
BEGIN;

-- 1. Documents : format du fichier ------------------------------------------------
ALTER TABLE rag_documents ADD COLUMN IF NOT EXISTS media_type text NOT NULL DEFAULT 'pdf';
ALTER TABLE rag_documents DROP CONSTRAINT IF EXISTS rag_documents_media_type_check;
ALTER TABLE rag_documents ADD CONSTRAINT rag_documents_media_type_check
    CHECK (media_type IN ('pdf', 'docx', 'doc', 'markdown', 'text', 'html', 'image'));

-- Cible du ON CONFLICT de PgDocumentRepository : l'expression doit être IDENTIQUE.
-- (Un index UNIQUE (space_id, source) "simple" ne suffit pas : NULL <> NULL, donc deux
-- documents communs de même nom seraient acceptés et l'upsert échouerait.)
CREATE UNIQUE INDEX IF NOT EXISTS rag_documents_space_source_key
    ON rag_documents ((COALESCE(space_id, '00000000-0000-0000-0000-000000000000'::uuid)), source);
CREATE INDEX IF NOT EXISTS rag_documents_updated_idx ON rag_documents (updated_at DESC);

-- 2. Chunks : localisation et origine ---------------------------------------------
ALTER TABLE rag_chunks ADD COLUMN IF NOT EXISTS page int;
ALTER TABLE rag_chunks ADD COLUMN IF NOT EXISTS section text;
ALTER TABLE rag_chunks ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'text';
ALTER TABLE rag_chunks DROP CONSTRAINT IF EXISTS rag_chunks_kind_check;
ALTER TABLE rag_chunks ADD CONSTRAINT rag_chunks_kind_check
    CHECK (kind IN ('text', 'table', 'ocr', 'caption'));

-- Plein texte. ⚠️ Si votre 001 a déjà une colonne tsvector, supprimez ces 2 lignes et
-- adaptez `content_tsv` dans rag_search.
ALTER TABLE rag_chunks ADD COLUMN IF NOT EXISTS content_tsv tsvector
    GENERATED ALWAYS AS (to_tsvector('french', content)) STORED;
CREATE INDEX IF NOT EXISTS rag_chunks_tsv_idx ON rag_chunks USING gin (content_tsv);

CREATE INDEX IF NOT EXISTS rag_chunks_document_idx ON rag_chunks (document_id, chunk_index);
CREATE INDEX IF NOT EXISTS rag_chunks_space_idx ON rag_chunks (space_id);
-- Vecteurs normalisés (normalize_embeddings=True) -> distance cosinus.
CREATE INDEX IF NOT EXISTS rag_chunks_embedding_idx
    ON rag_chunks USING hnsw (embedding vector_cosine_ops);

-- 3. Recherche hybride v2 ---------------------------------------------------------
-- Le type de retour change (section, kind) : CREATE OR REPLACE ne suffit pas.
DROP FUNCTION IF EXISTS rag_search(text, vector, uuid[], int);
DROP FUNCTION IF EXISTS rag_search(text, vector, uuid[], int, int);

CREATE FUNCTION rag_search(
    query_text      text,
    query_embedding vector,
    space_ids       uuid[],
    match_count     int,
    rrf_k           int DEFAULT 60
)
RETURNS TABLE (
    chunk_id    bigint,
    source      text,
    space_id    uuid,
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
-- Dense : le LIMIT est DANS la sous-requête, sinon l'index HNSW n'est pas utilisé
-- (un row_number() calculé sur toute la table force un parcours complet).
dense AS (
    SELECT id, row_number() OVER () AS r
    FROM (
        SELECT c.id
        FROM rag_chunks c
        WHERE c.space_id IS NULL OR c.space_id = ANY(space_ids)
        ORDER BY c.embedding <=> query_embedding
        LIMIT match_count * 2
    ) ranked
),
-- Plein texte en OU : websearch_to_tsquery combine les mots en ET, et une question en
-- langage naturel ("quelle est la durée du préavis de démission") ne trouve alors
-- presque jamais un passage contenant TOUS les mots : la branche plein texte de la
-- fusion RRF restait vide.
q AS (
    SELECT replace(websearch_to_tsquery('french', query_text)::text, ' & ', ' | ')::tsquery AS query
),
sparse AS (
    SELECT c.id, row_number() OVER (ORDER BY ts_rank_cd(c.content_tsv, q.query) DESC) AS r
    FROM rag_chunks c, q
    WHERE numnode(q.query) > 0
      AND c.content_tsv @@ q.query
      AND (c.space_id IS NULL OR c.space_id = ANY(space_ids))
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
SELECT c.id, doc.source, c.space_id, c.page, c.section, c.kind, c.content,
       f.score::double precision, f.dense_rank, f.sparse_rank
FROM fused f
JOIN rag_chunks c     ON c.id = f.id
JOIN rag_documents doc ON doc.id = c.document_id
ORDER BY f.score DESC, c.id
LIMIT match_count;
$$;

COMMIT;
