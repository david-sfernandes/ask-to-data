"""Testes de integração do executor (fixtures do banco em conftest.py).

Vários testes mandam SQL perigoso direto ao executor, sem o validador: é a
prova de que a segunda camada (transação READ ONLY, usuário de leitura,
timeout) segura sozinha o que escapar da primeira.
"""

import psycopg
import pytest

from ask_to_data.config import get_settings
from ask_to_data.errors.ErrorKind import ErrorKind
from ask_to_data.errors.QueryError import QueryError
from ask_to_data.query.executor import execute_query
from ask_to_data.sources.csv.importer import import_csv_source
from ask_to_data.sources.csv.types import CSVFile

pytestmark = pytest.mark.db

NAME = "teste_executor"


@pytest.fixture
def table(engine, clean_source) -> str:
    clean_source(NAME)
    rows = "".join(f"{i};{'SP' if i % 2 else 'RJ'}\n" for i in range(1, 11))
    result = import_csv_source(
        engine,
        NAME,
        [CSVFile.from_bytes("itens.csv", f"id;uf\n{rows}".encode())],
        readonly_role=get_settings().readonly_db_user,
        max_bytes=1024 * 1024,
    )
    return f"{result.schema}.itens"


def _error(conn: psycopg.Connection, sql: str, **kwargs) -> QueryError:
    with pytest.raises(QueryError) as caught:
        execute_query(conn, sql, **kwargs)
    return caught.value


def test_devolve_colunas_e_linhas(readonly, table):
    result = execute_query(
        readonly, f"SELECT uf, count(*) AS n FROM {table} GROUP BY uf ORDER BY uf"
    )

    assert result.columns == ["uf", "n"]
    assert result.rows == [("RJ", 5), ("SP", 5)]
    assert not result.truncated


def test_corta_em_max_rows_e_avisa(readonly, table):
    result = execute_query(readonly, f"SELECT id FROM {table} ORDER BY id", max_rows=3)

    assert result.rows == [(1,), (2,), (3,)]
    assert result.truncated


def test_exatamente_max_rows_nao_e_truncado(readonly, table):
    result = execute_query(readonly, f"SELECT id FROM {table}", max_rows=10)

    assert len(result.rows) == 10
    assert not result.truncated


def test_percent_no_sql_nao_e_marcador(readonly, table):
    result = execute_query(readonly, f"SELECT count(*) FROM {table} WHERE uf LIKE 'S%'")

    assert result.rows == [(5,)]


def test_nada_fica_aberto_depois(readonly, table):
    execute_query(readonly, f"SELECT 1 FROM {table}")
    _error(readonly, "SELECT coluna_que_nao_existe FROM " + table)

    # Sem transação pendurada: a conexão continua utilizável
    assert readonly.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    assert execute_query(readonly, "SELECT 1").rows == [(1,)]


# --- segunda camada: SQL perigoso direto no executor ---------------------------


@pytest.mark.parametrize(
    "sql",
    [
        # RETURNING: a instrução devolve linhas, então só o banco pode barrar
        "DELETE FROM {t} RETURNING id",
        "UPDATE {t} SET uf = 'XX' RETURNING id",
        "INSERT INTO {t} VALUES (99, 'XX') RETURNING id",
        "WITH d AS (DELETE FROM {t} RETURNING *) SELECT count(*) FROM d",
        "DROP TABLE {t}",
        "CREATE TABLE src_teste_executor.nova (a int)",
        "SELECT * INTO src_teste_executor.copia FROM {t}",
    ],
)
def test_escrita_e_barrada_pelo_banco(readonly, table, sql):
    error = _error(readonly, sql.format(t=table))

    assert error.kind == ErrorKind.SECURITY
    # E nada mudou
    assert execute_query(readonly, f"SELECT count(*) FROM {table}").rows == [(10,)]


def test_escrita_barrada_mesmo_com_o_usuario_da_aplicacao(engine, table):
    """O dono das tabelas PODE escrever; quem barra é a transação READ ONLY."""
    raw = engine.raw_connection()  # conexão psycopg do pool do app
    try:
        conn = raw.driver_connection
        assert isinstance(conn, psycopg.Connection)
        error = _error(conn, f"DELETE FROM {table} RETURNING id")
        assert error.kind == ErrorKind.SECURITY
        assert execute_query(conn, f"SELECT count(*) FROM {table}").rows == [(10,)]
    finally:
        raw.close()


def test_tabela_sem_permissao(readonly, table):
    error = _error(readonly, "SELECT * FROM app.sources")

    assert error.kind == ErrorKind.SECURITY


def test_timeout(readonly, table):
    error = _error(readonly, "SELECT pg_sleep(3)", timeout_seconds=1)

    assert error.kind == ErrorKind.TIMEOUT


def test_instrucao_sem_resultado(readonly, table):
    error = _error(readonly, "SET search_path = public")

    assert error.kind == ErrorKind.SECURITY


# --- erros que o LLM corrige ---------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT coluna_que_nao_existe FROM {t}",
        "SELECT * FROM {t} WHERE uf = 1",
        "SELECT 1 / 0",
        "SELEC 1",
    ],
)
def test_erro_do_sql_volta_como_invalido(readonly, table, sql):
    error = _error(readonly, sql.format(t=table))

    assert error.kind == ErrorKind.INVALID
    assert error.message  # a mensagem do Postgres, para o LLM corrigir


def test_conexao_fechada_e_infraestrutura(table):
    conn = psycopg.connect(get_settings().readonly_conninfo)
    conn.close()

    error = _error(conn, "SELECT 1")

    assert error.kind == ErrorKind.INFRASTRUCTURE
