CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
CREATE ROLE querydoctor_ro LOGIN PASSWORD 'readonly';
GRANT pg_read_all_stats TO querydoctor_ro;
ALTER ROLE querydoctor_ro SET default_transaction_read_only = on;
ALTER ROLE querydoctor_ro SET statement_timeout = '5s';
