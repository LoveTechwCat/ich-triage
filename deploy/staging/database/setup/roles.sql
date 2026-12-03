-- Idempotent: safe to run on every start.
SELECT format('CREATE ROLE orthanc LOGIN PASSWORD %L', :'orthanc_pw')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'orthanc') \gexec
ALTER ROLE orthanc WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'orthanc_pw';

SELECT 'CREATE DATABASE orthanc OWNER orthanc'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'orthanc') \gexec

REVOKE CONNECT ON DATABASE pacsdb FROM PUBLIC;
REVOKE CONNECT ON DATABASE orthanc FROM PUBLIC;
GRANT CONNECT ON DATABASE orthanc TO orthanc;

-- AI side: the worker owns database "ai" and its tables; the Triage API reads them and writes reviews.
SELECT format('CREATE ROLE ai_worker LOGIN PASSWORD %L', :'ai_worker_pw')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ai_worker') \gexec
ALTER ROLE ai_worker WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'ai_worker_pw';
SELECT format('CREATE ROLE triage_api LOGIN PASSWORD %L', :'triage_api_pw')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'triage_api') \gexec
ALTER ROLE triage_api WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'triage_api_pw';

SELECT 'CREATE DATABASE ai OWNER ai_worker'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'ai') \gexec

REVOKE CONNECT ON DATABASE ai FROM PUBLIC;
GRANT CONNECT ON DATABASE ai TO ai_worker, triage_api;
