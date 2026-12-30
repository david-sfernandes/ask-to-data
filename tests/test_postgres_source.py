"""Fonte Postgres externa, de ponta a ponta.

O "banco externo" é o próprio Postgres do Docker: um schema ext_teste, fora dos
src_* da aplicação, com duas tabelas ligadas por chave estrangeira de verdade.
"""

from collections.abc import Callable, Iterator
from typing import Any, cast

import pytest
from langchain_core.language_models import BaseChatModel
from pydantic import SecretStr
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from ask_to_data.config import Settings, get_settings
from ask_to_data.db.models import SourceConnection, SourceKind
from ask_to_data.errors import (
    ErrorKind,
    ExternalConnectionError,
    QueryError,
    SourceError,
)
from ask_to_data.graph.build import build_graph
from ask_to_data.graph.run import answer_question
from ask_to_data.graph.types import AnswerOutput, SQLOutput
from ask_to_data.query.executor import execute_query
from ask_to_data.sources.connections import readonly_connection
from ask_to_data.sources.secrets import generate_key
from ask_to_data.sources.service import SourceService
from ask_to_data.sources.types import PostgresSourceRequest

SCHEMA = "ext_teste"
NAME = "teste_externo"


@pytest.fixture(scope="module")
def external_schema(engine: Engine) -> Iterator[str]:
    """Cria o schema "externo" e dá leitura ao usuário somente leitura."""
    readonly = get_settings().readonly_db_user
    with engine.begin() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
        conn.execute(text(f"CREATE SCHEMA {SCHEMA}"))
        conn.execute(
            text(f"""
            CREATE TABLE {SCHEMA}.clientes (id int PRIMARY KEY, uf text NOT NULL);
            CREATE TABLE {SCHEMA}.pedidos (
                id int PRIMARY KEY,
                cliente_id int NOT NULL REFERENCES {SCHEMA}.clientes (id),
                valor numeric NOT NULL
            );
            INSERT INTO {SCHEMA}.clientes VALUES (1, 'SP'), (2, 'RJ');
            INSERT INTO {SCHEMA}.pedidos VALUES (1, 1, 10), (2, 1, 5), (3, 2, 7);
            GRANT USAGE ON SCHEMA {SCHEMA} TO {readonly};
            GRANT SELECT ON ALL TABLES IN SCHEMA {SCHEMA} TO {readonly};
            ANALYZE {SCHEMA}.clientes;
            ANALYZE {SCHEMA}.pedidos;
            """)
        )
    yield SCHEMA
    with engine.begin() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))


@pytest.fixture(scope="module")
def settings() -> Settings:
    return get_settings().model_copy(
        update={"sources_secret_key": SecretStr(generate_key())}
    )


@pytest.fixture
def service(engine: Engine, settings: Settings) -> SourceService:
    return SourceService(engine, settings)


@pytest.fixture
def request_for(
    external_schema: str, settings: Settings
) -> Callable[..., PostgresSourceRequest]:
    """Pedido de cadastro com o usuário de leitura; troque o que quiser."""

    def build(**changes: Any) -> PostgresSourceRequest:
        values: dict[str, Any] = {
            "name": NAME,
            "host": settings.postgres_host,
            "port": settings.postgres_port,
            "database": settings.postgres_db,
            "user": settings.readonly_db_user,
            "password": settings.readonly_db_password,
            "schema_name": external_schema,
            "sslmode": "disable",
        }
        return PostgresSourceRequest(**(values | changes))

    return build


# --- cadastro -----------------------------------------------------------------


def test_cadastra_e_gera_o_catalogo(service, request_for, clean_source):
    clean_source(NAME)

    result = service.add_source(request_for())

    assert sorted(result.tables) == ["clientes", "pedidos"]
    assert result.write_privileges is False  # usuário só de leitura
    source = service.get_source(result.source_id)
    assert source.kind is SourceKind.POSTGRES
    assert source.schema_name is None
    assert source.connection is not None
    assert source.connection.schema_name == SCHEMA
    assert source.include_values is False  # padrão em banco externo

    catalog = service.get_catalog(result.source_id)
    assert catalog.schema_name == SCHEMA
    relations = {(r.source.table, r.source.column, r.kind) for r in catalog.relations}
    assert ("pedidos", "cliente_id", "foreign_key") in relations


def test_senha_fica_criptografada(engine, service, request_for, clean_source, settings):
    clean_source(NAME)
    result = service.add_source(request_for())

    with Session(engine) as session:
        stored = session.scalar(
            select(SourceConnection.password_encrypted).where(
                SourceConnection.source_id == result.source_id
            )
        )
    assert stored is not None
    assert settings.readonly_db_password.get_secret_value() not in stored


def test_atualizar_catalogo(service, request_for, clean_source):
    clean_source(NAME)
    result = service.add_source(request_for())

    catalog = service.refresh_catalog(result.source_id)

    assert {t.name for t in catalog.tables} == {"clientes", "pedidos"}


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"password": SecretStr("errada")}, "usuário ou senha"),
        ({"schema_name": "nao_existe"}, "não existe"),
        ({"database": "banco_que_nao_existe"}, "banco"),
        ({"port": 1}, "conectar"),
    ],
)
def test_falhas_nao_gravam_nada(service, request_for, clean_source, changes, message):
    clean_source(NAME)

    with pytest.raises(ExternalConnectionError, match=message):
        service.add_source(request_for(**changes))

    assert NAME not in {s.name for s in service.list_sources()}


def test_mensagem_de_erro_nao_mostra_a_senha(service, request_for, clean_source):
    clean_source(NAME)
    with pytest.raises(ExternalConnectionError) as info:
        service.add_source(request_for(password=SecretStr("senha-que-vaza")))
    assert "senha-que-vaza" not in str(info.value)


def test_nome_repetido(service, request_for, clean_source):
    clean_source(NAME)
    service.add_source(request_for())

    with pytest.raises(SourceError, match="Já existe"):
        service.add_source(request_for())


def test_excluir_nao_mexe_no_banco_externo(engine, service, request_for, clean_source):
    clean_source(NAME)
    result = service.add_source(request_for())

    service.delete_source(result.source_id)

    with Session(engine) as session:
        assert session.get(SourceConnection, result.source_id) is None
        count = session.scalar(text(f"SELECT count(*) FROM {SCHEMA}.pedidos"))
    assert count == 3


# --- credencial com escrita ---------------------------------------------------


def test_credencial_com_escrita_cadastra_mas_nao_grava(
    service, request_for, clean_source, settings
):
    clean_source(NAME)
    # O usuário da aplicação é dono do schema: tem escrita
    result = service.add_source(
        request_for(user=settings.app_db_user, password=settings.app_db_password)
    )
    assert result.write_privileges is True

    source = service.get_source(result.source_id)
    with (
        readonly_connection(settings, source) as conn,
        pytest.raises(QueryError) as info,
    ):
        execute_query(conn, sql=f"DELETE FROM {SCHEMA}.pedidos RETURNING id")
    assert info.value.kind is ErrorKind.SECURITY

    with readonly_connection(settings, source) as conn:
        rows = execute_query(conn, sql=f"SELECT count(*) FROM {SCHEMA}.pedidos").rows
    assert rows == [(3,)]


# --- grafo --------------------------------------------------------------------


class _Model:
    def __init__(self, response: Any) -> None:
        self.response = response

    def invoke(self, _messages: Any) -> Any:
        return self.response


class _LLM:
    def __init__(self, sql: str) -> None:
        self.models = {
            SQLOutput: _Model(SQLOutput(sql=sql, explanation="explicação")),
            AnswerOutput: _Model(AnswerOutput(answer="SP gastou mais.")),
        }

    def with_structured_output(self, schema: type) -> _Model:
        return self.models[schema]


def _ask(engine, settings, source_id: int, sql: str):
    service = SourceService(engine, settings)
    graph = build_graph(service, cast(BaseChatModel, _LLM(sql)), settings)
    return answer_question(
        graph,
        engine,
        question="quem gastou mais?",
        source_id=source_id,
        llm_model="fake",
    )


def test_grafo_responde_sobre_a_fonte_externa(
    engine, service, request_for, clean_source, settings
):
    clean_source(NAME)
    result = service.add_source(request_for())

    answer = _ask(
        engine,
        settings,
        result.source_id,
        "SELECT c.uf, SUM(p.valor) AS total FROM pedidos p "
        "JOIN clientes c ON c.id = p.cliente_id GROUP BY c.uf ORDER BY total DESC",
    )

    state = answer.state
    assert state.error is None
    assert state.result is not None
    assert state.result.rows == [("SP", 15), ("RJ", 7)]
    assert answer.log_id is not None


def test_grafo_barra_escrita_mesmo_com_credencial_de_escrita(
    engine, service, request_for, clean_source, settings
):
    clean_source(NAME)
    result = service.add_source(
        request_for(user=settings.app_db_user, password=settings.app_db_password)
    )

    answer = _ask(engine, settings, result.source_id, "DELETE FROM pedidos")

    assert answer.state.error is not None
    assert answer.state.error.kind is ErrorKind.SECURITY
    with Session(engine) as session:
        assert session.scalar(text(f"SELECT count(*) FROM {SCHEMA}.pedidos")) == 3


def test_grafo_com_chave_trocada_da_erro_amigavel(
    engine, service, request_for, clean_source, settings
):
    clean_source(NAME)
    result = service.add_source(request_for())
    other = settings.model_copy(
        update={"sources_secret_key": SecretStr(generate_key())}
    )

    answer = _ask(engine, other, result.source_id, "SELECT 1")

    # O catálogo está salvo; a falha aparece ao conectar para executar
    assert answer.state.error is not None
    assert answer.state.error.kind is ErrorKind.INFRASTRUCTURE
    assert "SOURCES_SECRET_KEY" in answer.state.error.message
