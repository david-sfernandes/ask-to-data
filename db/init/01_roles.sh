#!/usr/bin/env bash
# Cria usuários e schemas da aplicação.
# Roda uma única vez, como superusuário, quando o volume do Postgres está vazio.
# As senhas vêm do .env (via docker-compose.yml) e nunca ficam neste arquivo.
set -euo pipefail

# Os valores entram como variáveis do psql (-v) e não por expansão do bash:
#   :"nome"  vira identificador entre aspas duplas (nome de role, schema, banco)
#   :'nome'  vira texto entre aspas simples (senha), com escape feito pelo psql
# O heredoc com 'SQL' entre aspas impede o bash de mexer no conteúdo.
psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  -v db="$POSTGRES_DB" \
  -v app_user="$APP_DB_USER" \
  -v app_password="$APP_DB_PASSWORD" \
  -v ro_user="$READONLY_DB_USER" \
  -v ro_password="$READONLY_DB_PASSWORD" \
  <<'SQL'

-- 1. Tirar os acessos que o Postgres dá a todo mundo (PUBLIC) por padrão.
--    Daqui em diante, só entra quem receber GRANT explícito.
REVOKE CONNECT, TEMPORARY ON DATABASE :"db" FROM PUBLIC;
REVOKE CONNECT, TEMPORARY ON DATABASE postgres FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM PUBLIC;

-- 2. Usuários
CREATE ROLE :"app_user" LOGIN PASSWORD :'app_password';
CREATE ROLE :"ro_user"  LOGIN PASSWORD :'ro_password';

GRANT CONNECT ON DATABASE :"db" TO :"app_user", :"ro_user";

-- CREATE no banco = poder criar schemas. O importador cria um schema
-- src_<fonte> por fonte de CSV (docs/decisoes.md, decisões 6 e 7).
GRANT CREATE ON DATABASE :"db" TO :"app_user";

-- 3. Schema dos metadados (fontes, importações, catálogo, log).
--    As tabelas são criadas pelas migrações do Alembic, não aqui.
--    O usuário de leitura não recebe nada neste schema.
CREATE SCHEMA app AUTHORIZATION :"app_user";

-- 4. Leitura nos dados importados: concedida pelo importador, schema a schema,
--    no momento em que cria a fonte. Não usamos ALTER DEFAULT PRIVILEGES global
--    porque ele também daria leitura nas tabelas novas de app (decisão 7).

-- 5. Padrões de sessão do usuário de leitura.
--    Não são a proteção principal: o próprio usuário consegue mudá-los com SET.
--    O que impede a escrita são os GRANTs. Estes são uma camada extra.
--    O search_path é definido pelo executor, conforme a fonte ativa.
ALTER ROLE :"ro_user" SET default_transaction_read_only = on;
ALTER ROLE :"ro_user" SET statement_timeout = '10s';
SQL
