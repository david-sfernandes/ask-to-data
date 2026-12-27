"""Fixtures compartilhadas pelos testes de integração (precisam do Postgres).

O pytest carrega este arquivo sozinho: as fixtures daqui ficam disponíveis em
todos os testes da pasta, sem import. Sem banco acessível, os testes que usam
`engine` são pulados (não falham):

    docker compose up -d && uv run ask-to-data setup && uv run pytest
"""

from collections.abc import Callable, Iterator

import psycopg
import pytest
from pydantic import ValidationError
from sqlalchemy import Engine, create_engine, delete, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ask_to_data.config import get_settings
from ask_to_data.db.models import Source
from ask_to_data.sources.csv.schema import drop_source_schema, schema_name_for


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    """Engine do usuário da aplicação, criada uma vez para toda a execução."""
    try:
        engine = create_engine(get_settings().app_db_url)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1 FROM app.sources LIMIT 1"))
    # ValidationError: .env ausente; SQLAlchemyError: banco fora do ar ou sem migração
    except (ValidationError, SQLAlchemyError) as error:
        pytest.skip(f"Postgres indisponível para testes de integração: {error}")
    yield engine
    engine.dispose()


@pytest.fixture
def readonly() -> Iterator[psycopg.Connection]:
    """Conexão do usuário somente leitura: o que o SQL do LLM vai usar.

    autocommit: cada comando na sua transação. Sem isso, o primeiro comando abre
    uma transação que já nasce read-only, e um SET feito no teste só valeria
    para a próxima, sem chegar a testar os GRANTs.
    """
    with psycopg.connect(get_settings().readonly_conninfo, autocommit=True) as conn:
        yield conn


@pytest.fixture
def clean_source(engine: Engine) -> Iterator[Callable[[str], str]]:
    """Garante que as fontes registradas não existem antes nem depois do teste.

    def test_algo(clean_source):
        nome = clean_source("teste_algo")   # apaga se sobrou de outra execução
        ...                                 # e apaga de novo no final
    """
    names: list[str] = []

    def register(name: str) -> str:
        _remove_source(engine, name)
        names.append(name)
        return name

    yield register
    for name in names:
        _remove_source(engine, name)


@pytest.fixture
def schema_exists(readonly: psycopg.Connection) -> Callable[[str], bool]:
    def check(schema: str) -> bool:
        row = readonly.execute(
            "SELECT 1 FROM information_schema.schemata WHERE schema_name = %s",
            (schema,),
        ).fetchone()
        return row is not None

    return check


def _remove_source(engine: Engine, name: str) -> None:
    with Session(engine) as session, session.begin():
        session.execute(delete(Source).where(Source.name == name))
        drop_source_schema(session, schema_name_for(name))
