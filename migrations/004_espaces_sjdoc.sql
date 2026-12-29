-- 004 : espaces = espaces du backend SJDOC (idEspace, entier). Plus de corpus commun.
--
-- Avant : space_id uuid, NULL = document commun à tous.
-- Après : space_id integer NOT NULL = idEspace SJDOC. Un document « pour tous » va dans
--         l'espace racine : tout membre le lit, car un membre lit tous ses ancêtres.
--
-- Les anciens UUID ne correspondent à aucun espace SJDOC : il n'y a RIEN à convertir.
-- La migration REFUSE de tourner si des documents ou des jobs existent : videz d'abord
-- (TRUNCATE rag_ingestion_jobs, rag_chunks, rag_documents;) puis réindexez après coup
-- avec scripts/ingest_folder.py --space <idEspace>.
BEGIN;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM rag_documents) OR EXISTS (SELECT 1 FROM rag_ingestion_jobs) THEN
        RAISE EXCEPTION USING
            MESSAGE = '004 : des documents ou des jobs existent (space_id en UUID).',
            HINT = 'TRUNCATE rag_ingestion_jobs, rag_chunks, rag_documents; puis relancer 004 et réindexer.';
    END IF;
END $$;

-- 1. L'ancienne fonction dépend du type uuid : on la retire d'abord.
DROP FUNCTION IF EXISTS rag_search(text, vector, uuid[], int, int);
DROP FUNCTION IF EXISTS rag_search(text, vector, uuid[], int);

-- 2. Colonnes : uuid NULL -> integer NOT NULL (tables vides, vérifié ci-dessus).
DROP INDEX IF EXISTS rag_documents_space_source_key;

ALTER TABLE rag_documents      ALTER COLUMN space_id TYPE integer USING NULL;
ALTER TABLE rag_chunks         ALTER COLUMN space_id TYPE integer USING NULL;
ALTER TABLE rag_ingestion_jobs ALTER COLUMN space_id TYPE integer USING NULL;

ALTER TABLE rag_documents      ALTER COLUMN space_id SET NOT NULL;
ALTER TABLE rag_chunks         ALTER COLUMN space_id SET NOT NULL;
ALTER TABLE rag_ingestion_jobs ALTER COLUMN space_id SET NOT NULL;

ALTER TABLE rag_documents      ADD CONSTRAINT rag_documents_space_id_check      CHECK (space_id > 0);
ALTER TABLE rag_chunks         ADD CONSTRAINT rag_chunks_space_id_check         CHECK (space_id > 0);
ALTER TABLE rag_ingestion_jobs ADD CONSTRAINT rag_ingestion_jobs_space_id_check CHECK (space_id > 0);

-- Cible du ON CONFLICT de DocumentRepository : (space_id, source), sans COALESCE.
CREATE UNIQUE INDEX rag_documents_space_source_key ON rag_documents (space_id, source);
-- rag_chunks_space_idx (002) suit le changement de type automatiquement.

-- 3. Recherche hybride v3 : mêmes règles que v2, filtrée sur les espaces SJDOC lisibles.
CREATE FUNCTION rag_search(
    query_text      text,
    query_embedding vector,
    space_ids       integer[],
    match_count     int,
    rrf_k           int DEFAULT 60
)
RETURNS TABLE (
    chunk_id    bigint,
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
JOIN rag_chunks c      ON c.id = f.id
JOIN rag_documents doc ON doc.id = c.document_id
ORDER BY f.score DESC, c.id
LIMIT match_count;
$$;

COMMIT;
