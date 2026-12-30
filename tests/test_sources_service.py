"""Testes de integração do SourceService (fixtures do banco em conftest.py)."""

import pytest
from psycopg import errors
from pydantic import SecretStr
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import Session

from ask_to_data.catalog.models import RelationKind
from ask_to_data.config import get_settings
from ask_to_data.db.models import Source, SourceCatalog, SourceImport, SourceKind
from ask_to_data.errors import (
    CSVImportError,
    SecretKeyError,
    SourceError,
    SourceNotFoundError,
)
from ask_to_data.sources import service as service_module
from ask_to_data.sources.csv.importer import import_csv_source
from ask_to_data.sources.csv.types import CSVFile, ImportResult
from ask_to_data.sources.service import SourceService
from ask_to_data.sources.types import CSVSourceRequest, PostgresSourceRequest

pytestmark = pytest.mark.db

# Nenhuma fonte real tem este id: a sequência de app.sources começa em 1
MISSING_ID = 2_000_000_000


@pytest.fixture
def service(engine: Engine) -> SourceService:
    return SourceService(engine, get_settings())


@pytest.fixture
def import_source(engine, clean_source):
    """Importa uma fonte CSV de teste pequena e devolve o resultado."""

    def run(name: str) -> ImportResult:
        clean_source(name)
        return import_csv_source(
            engine,
            name,
            [CSVFile.from_bytes("itens.csv", b"id;nome\n1;a\n2;b\n")],
            readonly_role=get_settings().readonly_db_user,
            max_bytes=1024 * 1024,
        )

    return run


# --- add_source ---------------------------------------------------------------


def test_add_csv_cria_a_fonte_pelo_service(service, clean_source, readonly):
    name = clean_source("teste_service_add")
    request = CSVSourceRequest(
        name=name, files=[CSVFile.from_bytes("itens.csv", b"id;nome\n1;a\n2;b\n")]
    )

    result = service.add_source(request)

    assert service.get_source(result.source_id).name == name
    count = readonly.execute(f"SELECT count(*) FROM {result.schema}.itens").fetchone()
    assert count == (2,)


def test_add_csv_usa_o_limite_das_configuracoes(engine, clean_source):
    name = clean_source("teste_service_limite")
    settings = get_settings().model_copy(update={"max_source_size_mb": 0})
    request = CSVSourceRequest(
        name=name, files=[CSVFile.from_bytes("a.csv", b"a\n1\n")]
    )

    with pytest.raises(CSVImportError, match="limite"):
        SourceService(engine, settings).add_source(request)


def test_add_postgres_sem_chave_recusa_antes_de_conectar(engine):
    settings = get_settings().model_copy(update={"sources_secret_key": None})
    request = PostgresSourceRequest(
        name="x", host="localhost", database="db", user="u", password=SecretStr("p")
    )
    # Os testes da fonte Postgres ficam em test_postgres_source.py
    with pytest.raises(SecretKeyError, match="gerar-chave"):
        SourceService(engine, settings).add_source(request)


# --- list_sources -------------------------------------------------------------


def test_list_devolve_objetos_utilizaveis_fora_da_sessao(service, import_source):
    imported = import_source("teste_service_lista")

    sources = {s.id: s for s in service.list_sources()}

    # Acessar atributos aqui, depois que o Session fechou, é o que quebraria
    # com expire_on_commit (o session.begin() numa leitura)
    source = sources[imported.source_id]
    assert source.name == "teste_service_lista"
    assert source.kind is SourceKind.CSV
    assert source.schema_name == "src_teste_service_lista"


def test_list_em_ordem_de_nome(service, import_source):
    import_source("teste_service_b")
    import_source("teste_service_a")

    names = [
        s.name for s in service.list_sources() if s.name.startswith("teste_service_")
    ]
    assert names == sorted(names)


# --- get_source ---------------------------------------------------------------


def test_get_devolve_a_fonte(service, import_source):
    imported = import_source("teste_service_get")

    source = service.get_source(imported.source_id)

    assert source.id == imported.source_id
    assert source.name == "teste_service_get"


def test_get_inexistente_levanta_erro_de_dominio(service):
    with pytest.raises(SourceNotFoundError) as caught:
        service.get_source(MISSING_ID)

    assert caught.value.source_id == MISSING_ID
    # A interface pode capturar só a base e mostrar a mensagem
    assert isinstance(caught.value, SourceError)


def test_relacionamento_nao_carregado_da_erro_claro(service, import_source):
    """lazy="raise": sem selectinload, imports não é buscado escondido."""
    imported = import_source("teste_service_lazy")
    source = service.get_source(imported.source_id)

    with pytest.raises(InvalidRequestError, match="lazy='raise'"):
        _ = source.imports


# --- delete_source ------------------------------------------------------------


def test_delete_apaga_registro_schema_e_importacoes(
    engine, service, import_source, schema_exists
):
    imported = import_source("teste_service_delete")
    assert schema_exists(imported.schema)

    service.delete_source(imported.source_id)

    with pytest.raises(SourceNotFoundError):
        service.get_source(imported.source_id)
    assert not schema_exists(imported.schema)
    with Session(engine) as session:
        remaining = session.scalar(
            select(func.count())
            .select_from(SourceImport)
            .where(SourceImport.source_id == imported.source_id)
        )
    assert remaining == 0  # ON DELETE CASCADE no banco (passive_deletes)


def test_delete_tira_o_acesso_do_usuario_de_leitura(service, import_source, readonly):
    imported = import_source("teste_service_acesso")
    table = f"{imported.schema}.itens"
    assert readonly.execute(f"SELECT count(*) FROM {table}").fetchone() == (2,)

    service.delete_source(imported.source_id)

    with pytest.raises(errors.UndefinedTable):
        readonly.execute(f"SELECT count(*) FROM {table}")


def test_delete_nao_afeta_outras_fontes(service, import_source, schema_exists):
    kept = import_source("teste_service_fica")
    removed = import_source("teste_service_sai")

    service.delete_source(removed.source_id)

    assert service.get_source(kept.source_id).name == "teste_service_fica"
    assert schema_exists(kept.schema)


def test_delete_inexistente_levanta_erro_de_dominio(service):
    with pytest.raises(SourceNotFoundError):
        service.delete_source(MISSING_ID)


def test_delete_de_fonte_postgres_nao_mexe_em_schema(
    engine, service, clean_source, monkeypatch
):
    """Fonte de banco externo não tem schema local: só o registro é apagado."""
    name = clean_source("teste_service_pg")
    with Session(engine) as session, session.begin():
        source = Source(name=name, kind=SourceKind.POSTGRES)
        session.add(source)
        session.flush()
        source_id = source.id

    dropped: list[str] = []
    monkeypatch.setattr(
        service_module, "drop_source_schema", lambda _s, schema: dropped.append(schema)
    )
    service.delete_source(source_id)

    assert dropped == []
    with pytest.raises(SourceNotFoundError):
        service.get_source(source_id)


def test_falha_no_meio_do_delete_desfaz_tudo(
    service, import_source, schema_exists, monkeypatch
):
    """Schema apagado e depois um erro: o rollback traz o schema e o registro de volta."""
    imported = import_source("teste_service_rollback")
    original = service_module.drop_source_schema

    def drop_then_fail(session, schema):
        original(session, schema)
        raise RuntimeError("falha simulada depois do DROP SCHEMA")

    monkeypatch.setattr(service_module, "drop_source_schema", drop_then_fail)
    with pytest.raises(RuntimeError):
        service.delete_source(imported.source_id)

    assert schema_exists(imported.schema)
    assert service.get_source(imported.source_id).name == "teste_service_rollback"


# --- catálogo -----------------------------------------------------------------

LOJA = [
    CSVFile.from_bytes(
        "clientes.csv",
        b"co_cliente;uf\n" + b"".join(f"{i};SP\n".encode() for i in range(1, 51)),
    ),
    CSVFile.from_bytes(
        "pedidos.csv",
        b"co_pedido;co_cliente\n"
        + b"".join(f"{i};{i % 50 + 1}\n".encode() for i in range(1, 501)),
    ),
]


def _saved_catalog(engine: Engine, source_id: int) -> SourceCatalog | None:
    with Session(engine) as session:
        return session.get(SourceCatalog, source_id)


def test_add_source_gera_e_salva_o_catalogo(engine, service, clean_source):
    name = clean_source("teste_service_catalogo")

    result = service.add_source(CSVSourceRequest(name=name, files=LOJA))

    saved = _saved_catalog(engine, result.source_id)
    assert saved is not None
    assert saved.import_version == 1
    catalog = service.get_catalog(result.source_id)
    assert {t.name for t in catalog.tables} == {"clientes", "pedidos"}
    assert catalog.include_values
    uf = catalog.tables[0].column("uf")
    assert uf is not None and uf.stats is not None
    assert uf.stats.common_values == ["SP"]
    # CSV não tem FK: a ligação vem da inferência, apontando para onde é única
    assert [(str(r.source), str(r.target), r.kind) for r in catalog.relations] == [
        ("pedidos.co_cliente", "clientes.co_cliente", RelationKind.INFERRED)
    ]


def test_add_source_sem_valores(service, clean_source):
    name = clean_source("teste_service_sem_valores")
    request = CSVSourceRequest(name=name, files=LOJA, include_values=False)

    result = service.add_source(request)

    assert not service.get_source(result.source_id).include_values
    catalog = service.get_catalog(result.source_id)
    assert not catalog.include_values
    uf = catalog.tables[0].column("uf")
    assert uf is not None and uf.stats is not None
    assert uf.stats.common_values is None


def test_reimportar_regera_o_catalogo(engine, service, clean_source):
    name = clean_source("teste_service_recatalogo")
    service.add_source(CSVSourceRequest(name=name, files=LOJA))
    other = [CSVFile.from_bytes("outra.csv", b"a;b\n1;2\n")]

    result = service.add_source(CSVSourceRequest(name=name, files=other))

    saved = _saved_catalog(engine, result.source_id)
    assert saved is not None and saved.import_version == 2
    assert [t.name for t in service.get_catalog(result.source_id).tables] == ["outra"]


def test_get_catalog_gera_quando_nao_existe(engine, service, import_source):
    # import_source chama o importador direto, sem passar pelo service
    imported = import_source("teste_service_catalogo_lazy")
    assert _saved_catalog(engine, imported.source_id) is None

    catalog = service.get_catalog(imported.source_id)

    assert [t.name for t in catalog.tables] == ["itens"]
    assert _saved_catalog(engine, imported.source_id) is not None


def test_delete_apaga_o_catalogo(engine, service, clean_source):
    name = clean_source("teste_service_catalogo_delete")
    result = service.add_source(CSVSourceRequest(name=name, files=LOJA))

    service.delete_source(result.source_id)

    assert _saved_catalog(engine, result.source_id) is None


def test_catalogo_de_fonte_inexistente(service):
    with pytest.raises(SourceNotFoundError):
        service.get_catalog(MISSING_ID)
