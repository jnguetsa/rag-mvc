-- 003 : file d'attente d'ingestion (traitée par le worker, voir IngestionWorker).
BEGIN;

CREATE TABLE IF NOT EXISTS rag_ingestion_jobs (
    id          uuid PRIMARY KEY,
    filename    text NOT NULL,
    owner_id    text NOT NULL,
    space_id    uuid,
    replace     boolean NOT NULL DEFAULT false,
    status      text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'running', 'succeeded', 'failed')),
    content     bytea,                -- effacé dès que le job est terminé
    size_bytes  int NOT NULL,
    document_id uuid REFERENCES rag_documents(id) ON DELETE SET NULL,
    result      jsonb NOT NULL DEFAULT '{}'::jsonb,
    error       text,
    attempts    int NOT NULL DEFAULT 0,
    created_at  timestamptz NOT NULL DEFAULT now(),
    started_at  timestamptz,
    finished_at timestamptz
);

-- Le worker cherche les jobs à faire : index partiel, minuscule.
CREATE INDEX IF NOT EXISTS rag_ingestion_jobs_todo_idx
    ON rag_ingestion_jobs (created_at) WHERE status IN ('pending', 'running');
CREATE INDEX IF NOT EXISTS rag_ingestion_jobs_owner_idx ON rag_ingestion_jobs (owner_id, created_at DESC);

COMMIT;
