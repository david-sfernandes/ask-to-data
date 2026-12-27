"""Schemas src_<fonte> das fontes de CSV: nome, criação e exclusão.

Usado pelo importador (recriar a fonte) e pelo service (excluir a fonte).
Rodam na transação da sessão recebida: quem chama decide quando confirmar.
"""

from psycopg import sql
from sqlalchemy.orm import Session

from ask_to_data.db.session import psycopg_cursor
from ask_to_data.sources.csv.parser import MAX_IDENTIFIER_LENGTH, normalize_identifier

SCHEMA_PREFIX = "src_"


def schema_name_for(source_name: str) -> str:
    """'Anatel' → 'src_anatel'. O prefixo evita colisão com app, public e pg_*."""
    name = normalize_identifier(source_name)
    return SCHEMA_PREFIX + name[: MAX_IDENTIFIER_LENGTH - len(SCHEMA_PREFIX)]


def create_source_schema(session: Session, schema: str, readonly_role: str) -> None:
    """Cria o schema vazio e deixa o usuário de leitura entrar nele.

    O SELECT nas tabelas é concedido depois que elas existirem (ver importer).
    """
    _check_is_source_schema(schema)
    with psycopg_cursor(session) as cursor:
        cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        cursor.execute(
            sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                sql.Identifier(schema), sql.Identifier(readonly_role)
            )
        )


def drop_source_schema(session: Session, schema: str) -> None:
    """Apaga o schema de uma fonte, com tudo o que há dentro.

    CASCADE: apaga as tabelas junto, e com elas as permissões dadas ao usuário
    de leitura. IF EXISTS: não falha se o schema já tiver sido apagado à mão.
    """
    _check_is_source_schema(schema)
    with psycopg_cursor(session) as cursor:
        cursor.execute(
            sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema))
        )


def _check_is_source_schema(schema: str) -> None:
    # Trava contra bug: um DROP ... CASCADE em 'app' apagaria todos os
    # metadados. Só schemas de fonte podem passar por aqui.
    if not schema.startswith(SCHEMA_PREFIX) or len(schema) == len(SCHEMA_PREFIX):
        raise ValueError(f"'{schema}' não é um schema de fonte ({SCHEMA_PREFIX}*).")
