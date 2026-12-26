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

-- 3. Schemas, ambos do usuário da aplicação.
--    app:      fontes, catálogo e log (o usuário de leitura não enxerga)
--    datasets: uma tabela por CSV importado
CREATE SCHEMA app      AUTHORIZATION :"app_user";
CREATE SCHEMA datasets AUTHORIZATION :"app_user";

-- 4. Leitura só em datasets.
--    USAGE permite "entrar" no schema; o SELECT é dado tabela a tabela.
GRANT USAGE ON SCHEMA datasets TO :"ro_user";

--    As tabelas ainda não existem: vão nascer quando o app importar um CSV.
--    Esta regra diz: "toda tabela que app_user criar em datasets
--    já nasce com SELECT para ro_user".
ALTER DEFAULT PRIVILEGES FOR ROLE :"app_user" IN SCHEMA datasets
  GRANT SELECT ON TABLES TO :"ro_user";

-- 5. Padrões de sessão.
--    Não são a proteção principal: o próprio usuário consegue mudá-los com SET.
--    O que impede a escrita são os GRANTs acima. Estes são uma camada extra.
ALTER ROLE :"ro_user" SET default_transaction_read_only = on;
ALTER ROLE :"ro_user" SET statement_timeout = '10s';
ALTER ROLE :"ro_user" SET search_path = datasets;

ALTER ROLE :"app_user" SET search_path = app;
SQL
