"""Testes de integração do importador: precisam do Postgres rodando.

    docker compose up -d && uv run ask-to-data setup && uv run pytest

Sem banco acessível, são pulados (não falham).
"""

import psycopg
import pytest
from psycopg import errors, sql
from pydantic import ValidationError
from sqlalchemy import Engine, create_engine, delete, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from ask_to_data.config import get_settings
from ask_to_data.db.models import Source, SourceImport
from ask_to_data.sources.csv import importer
from ask_to_data.sources.csv.importer import (
    CSVFile,
    CSVImportError,
    import_csv_source,
)
from ask_to_data.sources.csv.schema import drop_source_schema, schema_name_for

pytestmark = pytest.mark.db

SOURCE = "teste_importador"
SCHEMA = schema_name_for(SOURCE)
MB = 1024 * 1024

CLIENTES = CSVFile.from_bytes(
    "Clientes.csv", "id;nome;cidade\n1;Ana;São Paulo\n2;Bruno;\n".encode()
)
PEDIDOS = CSVFile.from_bytes(
    "pedidos.csv",
    b"id;cliente_id;valor;data\n10;1;1.234,56;31/12/2025\n11;1;10,5;01/01/2026\n"
    b"12;2;99;02/01/2026\n",
)


@pytest.fixture(scope="module")
def engine() -> Engine:
    try:
        engine = create_engine(get_settings().app_db_url)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1 FROM app.sources LIMIT 1"))
    # ValidationError: .env ausente; SQLAlchemyError: banco fora do ar ou sem migração
    except (ValidationError, SQLAlchemyError) as error:
        pytest.skip(f"Postgres indisponível para testes de integração: {error}")
    return engine


@pytest.fixture(autouse=True)
def clean(engine: Engine):
    def drop() -> None:
        with Session(engine) as session, session.begin():
            session.execute(delete(Source).where(Source.name == SOURCE))
            session.execute(
                text(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE')  # nome fixo do teste
            )

    drop()
    yield
    drop()


@pytest.fixture
def readonly():
    # autocommit: cada comando na sua transação. Sem isso, o primeiro comando
    # abre uma transação que já nasce read-only, e o SET do teste de permissões
    # só valeria para a próxima, sem chegar a testar os GRANTs.
    with psycopg.connect(get_settings().readonly_conninfo, autocommit=True) as conn:
        yield conn


def run_import(engine: Engine, *files: CSVFile, max_bytes: int = MB):
    return import_csv_source(
        engine,
        SOURCE,
        files,
        readonly_role=get_settings().readonly_db_user,
        max_bytes=max_bytes,
    )


def column_types(conn: psycopg.Connection, table: str) -> dict[str, str]:
    rows = conn.execute(
        "SELECT column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
        (SCHEMA, table),
    ).fetchall()
    return dict(rows)


def test_cria_schema_tabelas_e_registro(engine, readonly):
    result = run_import(engine, CLIENTES, PEDIDOS)

    assert result.schema == "src_teste_importador"
    assert result.version == 1
    assert [t.table for t in result.tables] == ["clientes", "pedidos"]

    assert column_types(readonly, "pedidos") == {
        "id": "bigint",
        "cliente_id": "bigint",
        "valor": "numeric",
        "data": "date",
    }
    total = readonly.execute(f"SELECT sum(valor) FROM {SCHEMA}.pedidos").fetchone()
    assert str(total[0]) == "1344.06"

    # Vazio no CSV vira NULL; acento preservado
    rows = readonly.execute(f"SELECT nome, cidade FROM {SCHEMA}.clientes ORDER BY id")
    assert rows.fetchall() == [("Ana", "São Paulo"), ("Bruno", None)]

    with Session(engine) as session:
        # imports tem lazy="raise": precisa ser carregado explicitamente
        source = session.scalar(
            select(Source)
            .where(Source.name == SOURCE)
            .options(selectinload(Source.imports))
        )
        assert source is not None
        assert source.schema_name == SCHEMA
        assert [i.version for i in source.imports] == [1]
        assert source.imports[0].tables[1]["rows"] == 3


def test_cabecalho_original_fica_como_comentario(engine, readonly):
    csv = CSVFile.from_bytes("x.csv", "Mês de Referência\n1\n".encode())
    run_import(engine, csv)
    comment = readonly.execute(
        "SELECT col_description(%s::regclass, 1)", (f"{SCHEMA}.x",)
    ).fetchone()
    assert comment == ("Mês de Referência",)


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO {s}.clientes (id) VALUES (3)",
        "UPDATE {s}.clientes SET nome = 'x'",
        "DELETE FROM {s}.clientes",
        "DROP TABLE {s}.clientes",
        "CREATE TABLE {s}.nova (id int)",
        "CREATE TEMP TABLE nova (id int)",
        "SELECT * FROM app.sources",
    ],
)
def test_leitura_nao_escreve_nem_ve_metadados(engine, readonly, statement):
    run_import(engine, CLIENTES)
    # Desligar o read-only da sessão não pode adiantar: quem barra são os GRANTs
    readonly.execute("SET default_transaction_read_only = off")
    with pytest.raises(errors.InsufficientPrivilege):
        readonly.execute(sql.SQL(statement.format(s=SCHEMA)))


def test_reimportar_substitui_a_fonte(engine, readonly):
    run_import(engine, CLIENTES, PEDIDOS)
    result = run_import(engine, PEDIDOS)

    assert result.version == 2
    tables = readonly.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = %s",
        (SCHEMA,),
    ).fetchall()
    assert tables == [("pedidos",)]  # clientes sumiu com o DROP SCHEMA

    with Session(engine) as session:
        versions = session.scalars(
            select(SourceImport.version)
            .join(Source)
            .where(Source.name == SOURCE)
            .order_by(SourceImport.version)
        ).all()
        assert versions == [1, 2]


@pytest.mark.parametrize(
    ("files", "max_bytes", "message"),
    [
        ([], MB, "Nenhum arquivo"),
        ([CLIENTES, PEDIDOS], 50, "limite"),
        ([CSVFile.from_bytes("dados.xlsx", b"a\n1\n")], MB, "Só arquivos .csv"),
        ([CLIENTES, CSVFile.from_bytes("clientes.csv", b"a\n1\n")], MB, "mesma tabela"),
    ],
)
def test_recusa_sem_gravar_nada(engine, readonly, files, max_bytes, message):
    with pytest.raises(CSVImportError, match=message):
        run_import(engine, *files, max_bytes=max_bytes)

    schema = readonly.execute(
        "SELECT 1 FROM information_schema.schemata WHERE schema_name = %s", (SCHEMA,)
    ).fetchone()
    assert schema is None


def test_arquivo_invalido_vira_erro_de_importacao(engine):
    with pytest.raises(CSVImportError, match="ruim.csv"):
        run_import(
            engine, PEDIDOS, CSVFile.from_bytes("ruim.csv", b"")
        )  # sem cabeçalho


def test_erro_no_meio_da_carga_desfaz_tudo(engine, readonly, monkeypatch):
    """Falha depois do DROP SCHEMA: a versão anterior tem que continuar lá."""
    run_import(engine, CLIENTES)

    original = importer._copy_rows

    def copy_que_falha(cursor, schema, table, file, layout):
        if table == "pedidos":
            raise RuntimeError("falha simulada no COPY")
        original(cursor, schema, table, file, layout)

    monkeypatch.setattr(importer, "_copy_rows", copy_que_falha)
    with pytest.raises(RuntimeError):
        run_import(engine, CLIENTES, PEDIDOS)

    count = readonly.execute(f"SELECT count(*) FROM {SCHEMA}.clientes").fetchone()
    assert count == (2,)
    with Session(engine) as session:
        versions = session.scalars(
            select(SourceImport.version).join(Source).where(Source.name == SOURCE)
        ).all()
        assert versions == [1]


def test_estatisticas_disponiveis_depois_da_importacao(engine, readonly):
    """O ANALYZE no fim da carga preenche pg_stats, que o catálogo vai usar."""
    run_import(engine, PEDIDOS)
    stats = readonly.execute(
        "SELECT attname, n_distinct FROM pg_stats"
        " WHERE schemaname = %s AND tablename = 'pedidos' ORDER BY attname",
        (SCHEMA,),
    ).fetchall()
    assert dict(stats)["cliente_id"] < 0 or dict(stats)["cliente_id"] == 2


@pytest.mark.parametrize("schema", ["app", "public", "src_"])
def test_drop_recusa_schema_que_nao_e_de_fonte(engine, schema):
    with Session(engine) as session, pytest.raises(ValueError, match="schema de fonte"):
        drop_source_schema(session, schema)


def test_drop_apaga_schema_e_tabelas(engine, readonly):
    run_import(engine, CLIENTES)
    with Session(engine) as session, session.begin():
        drop_source_schema(session, SCHEMA)
    schema = readonly.execute(
        "SELECT 1 FROM information_schema.schemata WHERE schema_name = %s", (SCHEMA,)
    ).fetchone()
    assert schema is None
