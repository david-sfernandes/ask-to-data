"""Testes de integração da introspecção (fixtures do banco em conftest.py).

O schema é montado à mão, com SQL, em vez de vir do importador de CSV: assim
dá para testar o que o CSV não gera (chave estrangeira, tabela sem permissão).
"""

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from ask_to_data.catalog.introspect import MAX_VALUES, introspect
from ask_to_data.catalog.models import Catalog, RelationKind
from ask_to_data.config import get_settings
from ask_to_data.sources.csv.schema import create_source_schema, schema_name_for

pytestmark = pytest.mark.db

NAME = "teste_catalogo"
SCHEMA = schema_name_for(NAME)


@pytest.fixture
def schema(engine: Engine, clean_source) -> str:
    clean_source(NAME)  # apaga o schema antes e depois do teste
    readonly_role = get_settings().readonly_db_user
    with Session(engine) as session, session.begin():
        create_source_schema(session, SCHEMA, readonly_role)
        for statement in [
            "CREATE TABLE {s}.clientes (co_cliente bigint PRIMARY KEY, uf text)",
            (
                "CREATE TABLE {s}.pedidos ("
                " id bigint, co_cliente bigint REFERENCES {s}.clientes,"
                " status text, valor numeric, codigo text, criado date)"
            ),
            "CREATE TABLE {s}.segredo (x text)",
            "COMMENT ON TABLE {s}.pedidos IS 'Pedidos feitos'",
            "COMMENT ON COLUMN {s}.pedidos.status IS 'Situação'",
            (
                "INSERT INTO {s}.clientes"
                " SELECT g, (ARRAY['SP','RJ','MG'])[g % 3 + 1]"
                " FROM generate_series(1, 300) g"
            ),
            # status: 3 valores (lista completa); codigo: 100 valores repetidos
            # (lista cortada em MAX_VALUES); valor: número (sem lista)
            (
                "INSERT INTO {s}.pedidos"
                " SELECT g, g % 300 + 1, (ARRAY['novo','pago','enviado'])[g % 3 + 1],"
                " g % 12, 'c' || (g % 100), date '2024-01-01' + g % 365"
                " FROM generate_series(1, 3000) g"
            ),
            "ANALYZE {s}.clientes",
            "ANALYZE {s}.pedidos",
            # Só clientes e pedidos são liberados: segredo fica de fora
            f"GRANT SELECT ON {{s}}.clientes, {{s}}.pedidos TO {readonly_role}",
        ]:
            session.execute(text(statement.format(s=SCHEMA)))
    return SCHEMA


def test_le_tabelas_colunas_e_comentarios(readonly, schema):
    catalog = introspect(readonly, schema, include_values=True)

    assert [t.name for t in catalog.tables] == ["clientes", "pedidos"]
    pedidos = catalog.table("pedidos")
    assert pedidos is not None
    assert pedidos.description == "Pedidos feitos"
    assert pedidos.estimated_rows == 3000
    assert [c.name for c in pedidos.columns] == [
        "id",
        "co_cliente",
        "status",
        "valor",
        "codigo",
        "criado",
    ]
    status = pedidos.column("status")
    assert status is not None
    assert status.data_type == "text"
    assert status.description == "Situação"


def test_tabela_sem_permissao_fica_de_fora(readonly, schema):
    catalog = introspect(readonly, schema, include_values=True)

    assert catalog.table("segredo") is None


def test_chave_estrangeira_declarada(readonly, schema):
    catalog = introspect(readonly, schema, include_values=True)

    assert [(str(r.source), str(r.target), r.kind) for r in catalog.relations] == [
        ("pedidos.co_cliente", "clientes.co_cliente", RelationKind.FOREIGN_KEY)
    ]


def _stats(catalog: Catalog, table: str, column: str):
    found = catalog.table(table)
    assert found is not None
    col = found.column(column)
    assert col is not None and col.stats is not None
    return col.stats


def test_valores_completos_parciais_e_ausentes(readonly, schema):
    catalog = introspect(readonly, schema, include_values=True)

    status = _stats(catalog, "pedidos", "status")
    assert sorted(status.common_values or []) == ["enviado", "novo", "pago"]
    assert status.common_values_complete
    assert status.estimated_distinct == 3

    codigo = _stats(catalog, "pedidos", "codigo")
    assert codigo.common_values is not None
    assert len(codigo.common_values) == MAX_VALUES
    assert not codigo.common_values_complete

    # Número: estatísticas sim, lista de valores não
    valor = _stats(catalog, "pedidos", "valor")
    assert valor.estimated_distinct == 12
    assert valor.common_values is None


def test_sem_valores_nada_sai_do_banco(readonly, schema):
    catalog = introspect(readonly, schema, include_values=False)

    assert not catalog.include_values
    status = _stats(catalog, "pedidos", "status")
    assert status.common_values is None
    assert status.estimated_distinct == 3  # a estrutura continua


def test_tabela_sem_analyze_vem_sem_estatisticas(engine, readonly, schema):
    with Session(engine) as session, session.begin():
        session.execute(text(f"CREATE TABLE {schema}.nova (a text)"))
        session.execute(
            text(f"GRANT SELECT ON {schema}.nova TO {get_settings().readonly_db_user}")
        )

    nova = introspect(readonly, schema, include_values=True).table("nova")

    assert nova is not None
    assert nova.estimated_rows is None
    assert nova.columns[0].stats is None


def test_intervalo_de_numeros_e_datas(readonly, schema):
    catalog = introspect(readonly, schema, include_values=True)

    # valor: todos os valores estão em most_common_vals (sem histograma);
    # comparado como número, não como texto
    valor = _stats(catalog, "pedidos", "valor")
    assert (valor.min_value, valor.max_value) == (
        "0",
        "11",
    )  # como texto, o máximo seria "9"
    # criado: 365 datas, a maioria no histograma (2024 é bissexto: dia 364 = 30/12)
    criado = _stats(catalog, "pedidos", "criado")
    assert (criado.min_value, criado.max_value) == ("2024-01-01", "2024-12-30")
    # texto não tem intervalo
    assert _stats(catalog, "pedidos", "status").min_value is None


def test_sem_valores_sem_intervalo(readonly, schema):
    catalog = introspect(readonly, schema, include_values=False)

    assert _stats(catalog, "pedidos", "criado").min_value is None
    assert _stats(catalog, "pedidos", "valor").max_value is None
