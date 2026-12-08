-- ============================================================
-- SmartCampus AI - Initialisation PostgreSQL
-- Exécuté automatiquement au premier démarrage du conteneur `db`
-- ============================================================

-- 1. Extensions
CREATE EXTENSION IF NOT EXISTS vector; 
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 2. Utilisateur applicatif à droits limités
\getenv app_user APP_DB_USER
\getenv app_password APP_DB_PASSWORD
SELECT current_database() AS dbname \gset

CREATE ROLE :"app_user" WITH LOGIN PASSWORD :'app_password'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

-- Il ne peut se connecter qu'à la base SmartCampus (pas aux autres bases)
REVOKE ALL ON DATABASE :"dbname" FROM PUBLIC;
REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE :"dbname" TO :"app_user";

-- Il possède le schéma public : Alembic peut y créer les tables (SA-17)
ALTER SCHEMA public OWNER TO :"app_user";