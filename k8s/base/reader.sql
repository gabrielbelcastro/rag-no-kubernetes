-- Run by the postgres image when it creates the database, that is, once per volume.
-- The API connects with this role: it can read what the load Job writes, and nothing else.
\getenv password READER_PASSWORD
CREATE ROLE rag_reader LOGIN PASSWORD :'password';
-- For the tables the owner creates from now on: the Job drops and recreates its table.
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO rag_reader;
