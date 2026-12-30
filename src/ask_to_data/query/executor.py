"""Executor: roda o SQL já validado e devolve as linhas.

Recebe a conexão de leitura (sources/connections.py) e, independente do
validador, ainda garante:
- transação READ ONLY e timeout próprios: valem também para um banco externo,
  onde o usuário pode não ter os padrões do nosso usuário de leitura;
- nada é gravado: a transação sempre termina em ROLLBACK;
- no máximo max_rows linhas, mesmo que o LIMIT falhe;
- o erro do Postgres vira um QueryError com tipo, para o grafo decidir se
  pede correção ao LLM ou encerra.
"""

from dataclasses import dataclass
from typing import Any, LiteralString, cast

import psycopg
from psycopg import errors

from ask_to_data.errors.ErrorKind import ErrorKind
from ask_to_data.errors.QueryError import QueryError
from ask_to_data.query.validator import MAX_ROWS

TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class QueryResult:
    columns: list[str]
    rows: list[tuple[Any, ...]]
    truncated: bool
    """True se havia mais linhas que max_rows: o resultado está incompleto."""


def execute_query(
    conn: psycopg.Connection,
    sql: str,
    *,
    max_rows: int = MAX_ROWS,
    timeout_seconds: int = TIMEOUT_SECONDS,
) -> QueryResult:
    try:
        # transaction() abre a transação (BEGIN) mesmo numa conexão em
        # autocommit, onde o SET TRANSACTION abaixo seria ignorado com um aviso.
        # force_rollback: termina sempre em ROLLBACK, com ou sem erro.
        with conn.transaction(force_rollback=True), conn.cursor() as cursor:
            # Precisa ser o primeiro comando da transação
            cursor.execute("SET TRANSACTION READ ONLY")
            # set_config(..., true) = SET LOCAL, mas aceita parâmetro
            cursor.execute(
                "SELECT set_config('statement_timeout', %s, true)",
                (f"{timeout_seconds}s",),
            )
            # Sem parâmetros, o psycopg manda o texto como está: um '%' do SQL
            # (LIKE '%x%') não é confundido com marcador
            # cast: o psycopg só aceita texto fixo no código (LiteralString),
            # para evitar SQL montado com valores do usuário. Aqui o SQL é
            # dinâmico de propósito: veio do LLM e passou pelo validador.
            cursor.execute(cast(LiteralString, sql))
            if cursor.description is None:
                raise QueryError(ErrorKind.SECURITY, "A instrução não é uma consulta.")
            columns = [column.name for column in cursor.description]
            # Uma a mais que o limite: é como se sabe se havia mais linhas
            rows = cursor.fetchmany(max_rows + 1)
    except psycopg.Error as error:
        raise _classify(error) from error

    return QueryResult(
        columns=columns, rows=rows[:max_rows], truncated=len(rows) > max_rows
    )


def _classify(error: psycopg.Error) -> QueryError:
    # QueryCanceled antes de OperationalError: é uma subclasse dele
    if isinstance(error, errors.QueryCanceled):
        return QueryError(
            ErrorKind.TIMEOUT,
            "A consulta demorou demais e foi cancelada. Tente uma pergunta mais "
            "específica (um período menor, menos agrupamentos).",
        )
    if isinstance(error, (errors.InsufficientPrivilege, errors.ReadOnlySqlTransaction)):
        return QueryError(ErrorKind.SECURITY, "Acesso negado pelo banco.")
    # Erros do próprio SQL (coluna inexistente, tipo errado, divisão por zero):
    # a mensagem do Postgres é o que o LLM precisa para corrigir
    if isinstance(error, (errors.ProgrammingError, errors.DataError)):
        return QueryError(ErrorKind.INVALID, _postgres_message(error))
    return QueryError(
        ErrorKind.INFRASTRUCTURE,
        f"Falha ao falar com o banco: {_postgres_message(error)}",
    )


def _postgres_message(error: psycopg.Error) -> str:
    diag = error.diag
    message = diag.message_primary or str(error).strip()
    if diag.message_hint:
        message += f" (dica: {diag.message_hint})"
    return message
