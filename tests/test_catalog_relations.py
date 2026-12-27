"""Testes das relações inferidas (função pura: não precisam do banco)."""

from datetime import UTC, datetime

from ask_to_data.catalog.models import (
    Catalog,
    Column,
    ColumnRef,
    ColumnStats,
    Relation,
    RelationKind,
    Table,
)
from ask_to_data.catalog.relations import infer_relations, with_inferred_relations


def _column(name: str, data_type: str = "bigint", distinct: int | None = None):
    stats = None if distinct is None else ColumnStats(estimated_distinct=distinct)
    return Column(name=name, data_type=data_type, nullable=True, stats=stats)


def _table(name: str, rows: int | None, *columns: Column) -> Table:
    return Table(name=name, estimated_rows=rows, columns=list(columns))


def _catalog(*tables: Table, relations: list[Relation] | None = None) -> Catalog:
    return Catalog(
        schema_name="src_teste",
        tables=list(tables),
        relations=relations or [],
        include_values=True,
        generated_at=datetime.now(UTC),
    )


def _pairs(relations: list[Relation]) -> set[tuple[str, str]]:
    return {(str(r.source), str(r.target)) for r in relations}


def test_mesma_coluna_aponta_para_a_tabela_onde_ela_e_unica():
    reclamacoes = _table("reclamacoes", 80_000, _column("co_municipio", distinct=2_600))
    municipios = _table("municipios", 5_570, _column("co_municipio", distinct=5_570))

    relations = infer_relations([reclamacoes, municipios])

    assert _pairs(relations) == {
        ("reclamacoes.co_municipio", "municipios.co_municipio")
    }
    assert relations[0].kind == RelationKind.INFERRED


def test_tres_tabelas_apontam_todas_para_a_mais_unica():
    tables = [
        _table("a", 1_000, _column("co_cliente", distinct=100)),
        _table("clientes", 100, _column("co_cliente", distinct=100)),
        _table("b", 500, _column("co_cliente", distinct=90)),
    ]

    assert _pairs(infer_relations(tables)) == {
        ("a.co_cliente", "clientes.co_cliente"),
        ("b.co_cliente", "clientes.co_cliente"),
    }


def test_tipos_diferentes_nao_relacionam():
    tables = [
        _table("a", 10, _column("codigo_ibge", "bigint")),
        _table("b", 10, _column("codigo_ibge", "text")),
    ]

    assert infer_relations(tables) == []


def test_nomes_genericos_sao_ignorados():
    tables = [
        _table("a", 10, _column("id"), _column("ano"), _column("Nome", "text")),
        _table("b", 10, _column("id"), _column("ano"), _column("Nome", "text")),
    ]

    assert infer_relations(tables) == []


def test_sem_estatisticas_o_resultado_e_estavel():
    tables = [_table("b", None, _column("co_x")), _table("a", None, _column("co_x"))]

    # Mesma entrada em qualquer ordem → mesma resposta
    assert infer_relations(tables) == infer_relations(list(reversed(tables)))
    assert len(infer_relations(tables)) == 1


def test_coluna_numa_tabela_so_nao_gera_relacao():
    assert infer_relations([_table("a", 10, _column("co_x"))]) == []


def test_chave_estrangeira_declarada_tem_prioridade():
    fk = Relation(
        source=ColumnRef(table="pedidos", column="co_cliente"),
        target=ColumnRef(table="clientes", column="co_cliente"),
        kind=RelationKind.FOREIGN_KEY,
    )
    catalog = _catalog(
        # Pelas estatísticas a inferência inverteria a direção; mesmo assim,
        # o par já coberto pela FK não ganha uma relação inferida
        _table("pedidos", 10, _column("co_cliente", distinct=10)),
        _table("clientes", 100, _column("co_cliente", distinct=5)),
        relations=[fk],
    )

    assert with_inferred_relations(catalog).relations == [fk]


def test_with_inferred_relations_devolve_um_novo_catalogo():
    catalog = _catalog(
        _table("a", 10, _column("co_x", distinct=2)),
        _table("b", 10, _column("co_x", distinct=10)),
    )

    result = with_inferred_relations(catalog)

    assert catalog.relations == []  # o original não muda (frozen)
    assert _pairs(result.relations) == {("a.co_x", "b.co_x")}
