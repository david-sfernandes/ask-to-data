"""Utilitários de sessão do SQLAlchemy."""

from collections.abc import Iterator
from contextlib import contextmanager

from psycopg import Cursor
from sqlalchemy.orm import Session


@contextmanager
def psycopg_cursor(session: Session) -> Iterator[Cursor]:
    """Cursor do psycopg na MESMA conexão e transação da sessão.

    Para o que o SQLAlchemy não faz bem: COPY e comandos com identificadores
    dinâmicos (nomes de schema e tabela), montados com psycopg.sql.Identifier.
    Tudo o que rodar aqui é confirmado ou desfeito junto com a sessão.

        session.connection()   conexão do SQLAlchemy em uso pela sessão
          .connection          wrapper do pool de conexões
          .driver_connection   a conexão do psycopg de fato
    """
    raw = session.connection().connection.driver_connection
    if raw is None:  # só acontece com a conexão já invalidada
        raise RuntimeError("Sessão sem conexão ativa com o banco.")
    with raw.cursor() as cursor:
        yield cursor
