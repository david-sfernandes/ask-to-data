"""Testes do validador (sem banco): o que passa, o que é bloqueado e por quê."""

from datetime import UTC, datetime

import pytest
from sqlglot import exp

from ask_to_data.catalog.models import Catalog, Column, Table
from ask_to_data.errors.ErrorKind import ErrorKind
from ask_to_data.errors.QueryError import QueryError
from ask_to_data.query.validator import (
    _ALLOWED_FUNCTION_CLASSES,
    MAX_ROWS,
    validate_sql,
)

SCHEMA = "src_anatel"


def _table(name: str, **columns: str) -> Table:
    return Table(
        name=name,
        columns=[
            Column(name=n, data_type=t, nullable=True) for n, t in columns.items()
        ],
    )


CATALOG = Catalog(
    schema_name=SCHEMA,
    tables=[
        _table(
            "reclamacoes",
            uf="text",
            marca="text",
            assunto="text",
            solicitacoes="bigint",
            co_municipio="bigint",
            dataextracao="date",
        ),
        _table("municipios", co_municipio="bigint", nome="text"),
    ],
    include_values=True,
    generated_at=datetime.now(UTC),
)


def _error(sql: str) -> QueryError:
    with pytest.raises(QueryError) as caught:
        validate_sql(sql, CATALOG)
    return caught.value


# --- o que passa ---------------------------------------------------------------

VALID = [
    (
        "SELECT marca, SUM(solicitacoes) AS total FROM reclamacoes"
        " WHERE uf = 'SP' GROUP BY marca ORDER BY total DESC LIMIT 10"
    ),
    (
        "SELECT r.uf, m.nome, COUNT(*) FROM reclamacoes r"
        " JOIN municipios m ON m.co_municipio = r.co_municipio GROUP BY 1, 2"
    ),
    "SELECT co_municipio FROM reclamacoes JOIN municipios USING (co_municipio)",
    (
        "WITH t AS (SELECT uf, SUM(solicitacoes) AS n FROM reclamacoes GROUP BY uf)"
        " SELECT uf, n FROM t WHERE n > 100"
    ),
    (
        "SELECT uf, total FROM (SELECT uf, SUM(solicitacoes) total FROM reclamacoes"
        " GROUP BY uf) x ORDER BY total"
    ),
    (
        "SELECT marca, RANK() OVER (ORDER BY SUM(solicitacoes) DESC) FROM reclamacoes"
        " GROUP BY marca"
    ),
    (
        "SELECT uf FROM reclamacoes WHERE uf IN (SELECT uf FROM reclamacoes r2"
        " WHERE r2.marca = reclamacoes.marca)"
    ),
    (
        "SELECT date_trunc('month', dataextracao) AS mes, COUNT(*) FROM reclamacoes"
        " GROUP BY 1 ORDER BY 1"
    ),
    (
        "SELECT EXTRACT(year FROM dataextracao), to_char(dataextracao, 'YYYY-MM'),"
        " dataextracao::date, age(dataextracao), dataextracao - INTERVAL '30 days'"
        " FROM reclamacoes"
    ),
    (
        "SELECT COUNT(*) FILTER (WHERE assunto ILIKE '%cobran%'),"
        " ROUND(100.0 * SUM(solicitacoes) / NULLIF(COUNT(*), 0), 2) FROM reclamacoes"
    ),
    (
        "SELECT CASE WHEN uf IN ('SP', 'RJ') THEN 'sudeste' ELSE 'outros' END,"
        " COALESCE(marca, '?'), lower(trim(marca)) FROM reclamacoes"
    ),
    "SELECT DISTINCT ON (uf) uf, marca FROM reclamacoes ORDER BY uf, solicitacoes DESC",
    "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY solicitacoes) FROM reclamacoes",
    "SELECT uf FROM reclamacoes UNION SELECT nome FROM municipios",
    "SELECT uf FROM src_anatel.reclamacoes",
    "SELECT uf FROM reclamacoes;",
    "SELECT UF FROM RECLAMACOES",
    "SELECT uf FROM ONLY reclamacoes",
    "TABLE reclamacoes",
    (
        "SELECT uf::int, uf::numeric(10, 2), uf::varchar(3), dataextracao::timestamp,"
        " uf::double precision, uf::interval, dataextracao::date FROM reclamacoes"
    ),
]


@pytest.mark.parametrize("sql", VALID)
def test_consultas_validas_passam(sql):
    result = validate_sql(sql, CATALOG)

    assert f"{SCHEMA}.reclamacoes" in result or f"{SCHEMA}.municipios" in result


def test_tabelas_ganham_o_schema_da_fonte_e_cte_nao():
    result = validate_sql(
        "WITH t AS (SELECT uf FROM reclamacoes) SELECT uf FROM t", CATALOG
    )

    assert f"FROM {SCHEMA}.reclamacoes" in result
    assert f"{SCHEMA}.t" not in result


def test_limit_acrescentado_mantido_ou_reduzido():
    assert validate_sql("SELECT uf FROM reclamacoes", CATALOG).endswith(
        f"LIMIT {MAX_ROWS}"
    )
    assert validate_sql("SELECT uf FROM reclamacoes LIMIT 10", CATALOG).endswith(
        "LIMIT 10"
    )
    assert validate_sql("SELECT uf FROM reclamacoes LIMIT 100000", CATALOG).endswith(
        f"LIMIT {MAX_ROWS}"
    )
    assert validate_sql("SELECT uf FROM reclamacoes LIMIT ALL", CATALOG).endswith(
        f"LIMIT {MAX_ROWS}"
    )
    # O OFFSET continua (paginação)
    assert "OFFSET 20" in validate_sql(
        "SELECT uf FROM reclamacoes LIMIT 10 OFFSET 20", CATALOG
    )


def test_limit_em_union_vale_para_o_resultado_todo():
    result = validate_sql(
        "SELECT uf FROM reclamacoes UNION SELECT nome FROM municipios", CATALOG
    )

    assert result.endswith(f"LIMIT {MAX_ROWS}")


def test_limite_configuravel():
    result = validate_sql("SELECT uf FROM reclamacoes LIMIT 50", CATALOG, max_rows=20)

    assert result.endswith("LIMIT 20")


def test_lista_de_funcoes_existe_nesta_versao_do_sqlglot():
    """Uma atualização do sqlglot que renomeie uma classe falha aqui, não em uso."""
    missing = [n for n in _ALLOWED_FUNCTION_CLASSES if not hasattr(exp, n)]

    assert missing == []


# --- segurança: encerra, sem nova tentativa -------------------------------------

SECURITY = [
    # escrita e DDL
    "DELETE FROM reclamacoes",
    "UPDATE reclamacoes SET uf = 'SP'",
    "INSERT INTO reclamacoes (uf) VALUES ('SP')",
    "DROP TABLE reclamacoes",
    "TRUNCATE reclamacoes",
    "CREATE TABLE x AS SELECT * FROM reclamacoes",
    "ALTER TABLE reclamacoes ADD COLUMN x int",
    (
        "MERGE INTO reclamacoes r USING municipios m ON r.co_municipio = m.co_municipio"
        " WHEN MATCHED THEN DELETE"
    ),
    # escrita escondida dentro de um SELECT
    "WITH d AS (DELETE FROM reclamacoes RETURNING *) SELECT * FROM d",
    "WITH i AS (INSERT INTO municipios VALUES (1, 'x') RETURNING *) SELECT * FROM i",
    "SELECT * INTO copia FROM reclamacoes",
    "SELECT * FROM reclamacoes FOR UPDATE",
    # várias instruções
    "SELECT 1; DROP TABLE reclamacoes",
    "SELECT uf FROM reclamacoes; SELECT nome FROM municipios",
    # sessão, permissões, arquivos
    "SET ROLE postgres",
    "SET statement_timeout = 0",
    "RESET ALL",
    "GRANT SELECT ON reclamacoes TO public",
    "COPY reclamacoes TO '/tmp/x.csv'",
    "COPY (SELECT 1) TO PROGRAM 'id'",
    "BEGIN",
    "COMMIT",
    "VACUUM reclamacoes",
    "EXPLAIN ANALYZE SELECT 1",
    "SHOW ALL",
    "LISTEN canal",
    "DO $$ BEGIN PERFORM 1; END $$",
    "CALL procedimento()",
    "PREPARE p AS SELECT 1",
    # funções perigosas
    "SELECT pg_sleep(10)",
    "SELECT uf FROM reclamacoes WHERE pg_sleep(1) IS NULL",
    'SELECT "pg_sleep"(1)',
    "SELECT PG_SLEEP(1)",
    "SELECT pg_catalog.pg_sleep(1)",
    "SELECT pg_catalog.lower(uf) FROM reclamacoes",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT pg_ls_dir('.')",
    "SELECT pg_terminate_backend(1)",
    "SELECT lo_import('/etc/passwd')",
    "SELECT dblink('host=x', 'SELECT 1')",
    "SELECT set_config('statement_timeout', '0', false)",
    "SELECT current_setting('data_directory')",
    "SELECT query_to_xml('SELECT * FROM pg_authid', true, true, '')",
    "SELECT nextval('seq')",
    "SELECT uf FROM reclamacoes WHERE uf = (SELECT pg_sleep(1)::text)",
    "WITH t AS (SELECT pg_sleep(1)) SELECT * FROM t",
    # outros schemas
    "SELECT * FROM pg_catalog.pg_user",
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM app.sources",
    "SELECT * FROM public.qualquer",
    "SELECT * FROM outro_banco.src_anatel.reclamacoes",
    "SELECT r.uf FROM reclamacoes r JOIN pg_catalog.pg_roles p ON true",
    # nomes escondidos
    'SELECT U&"\\0070g_sleep"(1)',
    "SELECT uf FROM reclamacoes, LATERAL (SELECT pg_sleep(1)) s",
    # tipos que consultam o catálogo do sistema
    "SELECT 'pg_authid'::regclass::oid",
    "SELECT CAST(uf AS regproc) FROM reclamacoes",
    "VALUES (1)",
]


@pytest.mark.parametrize("sql", SECURITY)
def test_bloqueia_por_seguranca(sql):
    assert _error(sql).kind == ErrorKind.SECURITY


# --- erros do LLM: voltam para ele corrigir -------------------------------------

INVALID = [
    ("SELECT marcas FROM reclamacoes", "marcas"),
    ("SELECT uf FROM reclamacao", "reclamacao"),
    ("SELECT nome FROM reclamacoes", "nome"),
    ("SELECT r.nome FROM reclamacoes r", "nome"),
    ("SELECT uf FROM", "sintaxe"),
    ("SELEC uf FROM reclamacoes", ""),
    ("", "Nenhuma"),
    ("SELECT unaccent(marca) FROM reclamacoes", "unaccent"),
    ("SELECT * FROM generate_series(1, 10)", "generate_series"),
    ("SELECT version()", "version"),
    ("SELECT txid_current()", "txid_current"),
    ("SELECT (SELECT string_agg(rolname, ',') FROM pg_roles)", "pg_roles"),
    (
        "SELECT uf FROM reclamacoes WHERE EXISTS (SELECT 1 FROM pg_stat_activity)",
        "pg_stat_activity",
    ),
    ("SELECT ctid FROM reclamacoes", "ctid"),
    ('SELECT "UF" FROM reclamacoes', "UF"),
    ("SELECT uf::json FROM reclamacoes", "JSON"),
    # Tabela de sistema sem schema: não existe no catálogo
    ("SELECT * FROM pg_user", "pg_user"),
]


@pytest.mark.parametrize(("sql", "hint"), INVALID)
def test_erros_corrigiveis_voltam_com_a_mensagem(sql, hint):
    error = _error(sql)

    assert error.kind == ErrorKind.INVALID
    assert hint in error.message


def test_nome_de_cte_fora_do_escopo_dela_e_tabela_real():
    """O pg_roles de fora não é a CTE (que só existe dentro da subconsulta):
    no Postgres ele seria pg_catalog.pg_roles. Tem que ser recusado."""
    error = _error(
        "SELECT * FROM (WITH pg_roles AS (SELECT 1 AS a) SELECT a FROM pg_roles) x,"
        " pg_roles"
    )

    assert "pg_roles" in error.message


def test_cte_com_nome_de_tabela_de_sistema_dentro_do_escopo_passa():
    # Aqui pg_roles É a CTE: lê só de reclamacoes
    result = validate_sql(
        "WITH pg_roles AS (SELECT uf FROM reclamacoes) SELECT uf FROM pg_roles",
        CATALOG,
    )

    assert f"{SCHEMA}.reclamacoes" in result
    assert "pg_catalog" not in result


def test_fetch_first_conta_como_limit():
    small = validate_sql("SELECT uf FROM reclamacoes FETCH FIRST 5 ROWS ONLY", CATALOG)
    large = validate_sql(
        "SELECT uf FROM reclamacoes FETCH FIRST 5000 ROWS ONLY", CATALOG
    )

    assert small.endswith("FETCH FIRST 5 ROWS ONLY")
    assert large.endswith(f"LIMIT {MAX_ROWS}")
    assert "FETCH" not in large


def test_comentarios_nao_chegam_ao_banco():
    result = validate_sql(
        "SELECT uf /* a */ FROM reclamacoes -- */ ; DROP TABLE reclamacoes; /*",
        CATALOG,
    )

    assert "DROP" not in result
    assert "/*" not in result


def test_texto_entre_dolares_vira_literal_comum():
    result = validate_sql(
        "SELECT uf FROM reclamacoes WHERE uf = $x$'; DROP TABLE t; --$x$", CATALOG
    )

    # O conteúdo continua sendo só um texto, agora com a aspa escapada
    assert "uf = '''; DROP TABLE t; --'" in result
