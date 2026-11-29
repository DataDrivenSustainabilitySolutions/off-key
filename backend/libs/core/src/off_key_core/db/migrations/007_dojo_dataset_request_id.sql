-- An import's request id lets a retried import return the dataset it made.
ALTER TABLE dojo_datasets ADD COLUMN IF NOT EXISTS request_id TEXT;
ALTER TABLE dojo_datasets ADD CONSTRAINT dojo_datasets_request_id_key UNIQUE (request_id);
