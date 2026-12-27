"""Relações inferidas: possíveis JOINs que o banco não declara (decisão 8).

CSV não tem chave estrangeira. A heurística: colunas com o MESMO nome e o
MESMO tipo em tabelas diferentes provavelmente se ligam (ex.:
reclamacoes.co_municipio e municipios.co_municipio). É uma sugestão para o LLM,
marcada como "inferred"; chaves estrangeiras reais têm prioridade.

Função pura (Catalog → Catalog): não fala com o banco e é testada sem ele.
"""

from collections import defaultdict

from ask_to_data.catalog.models import (
    Catalog,
    Column,
    ColumnRef,
    Relation,
    RelationKind,
    Table,
)

# Nomes que aparecem em muitas tabelas sem significar a mesma coisa: ligar
# pedidos.id a clientes.id, ou duas tabelas pelo "ano", geraria JOINs errados
GENERIC_NAMES = {
    "id",
    "nome",
    "name",
    "descricao",
    "description",
    "tipo",
    "type",
    "status",
    "situacao",
    "data",
    "date",
    "valor",
    "value",
    "codigo",
    "code",
    "ano",
    "mes",
    "dia",
    "year",
    "month",
    "day",
    "linha",
    "created_at",
    "updated_at",
    "observacao",
}


def with_inferred_relations(catalog: Catalog) -> Catalog:
    """Devolve o catálogo com as relações inferidas somadas às declaradas."""
    declared = {frozenset({str(r.source), str(r.target)}) for r in catalog.relations}
    inferred = [
        r
        for r in infer_relations(catalog.tables)
        if frozenset({str(r.source), str(r.target)}) not in declared
    ]
    if not inferred:
        return catalog
    # O catálogo é imutável (frozen): model_copy gera um novo com a mudança
    return catalog.model_copy(update={"relations": [*catalog.relations, *inferred]})


def infer_relations(tables: list[Table]) -> list[Relation]:
    groups: dict[tuple[str, str], list[tuple[Table, Column]]] = defaultdict(list)
    for table in tables:
        for column in table.columns:
            if column.name.lower() not in GENERIC_NAMES:
                groups[(column.name, column.data_type)].append((table, column))

    relations: list[Relation] = []
    for (name, _type), members in sorted(groups.items()):
        if len(members) < 2:
            continue
        # O "lado um" do JOIN é a tabela onde a coluna mais se aproxima de um
        # identificador (valores distintos ≈ linhas): municipios.co_municipio
        # é único, reclamacoes.co_municipio se repete. As outras apontam para ela.
        target_table, _ = max(members, key=lambda m: (_uniqueness(*m), m[0].name))
        target = ColumnRef(table=target_table.name, column=name)
        relations.extend(
            Relation(
                source=ColumnRef(table=table.name, column=name),
                target=target,
                kind=RelationKind.INFERRED,
            )
            for table, _ in members
            if table is not target_table
        )
    return relations


def _uniqueness(table: Table, column: Column) -> float:
    """De 0 a 1: quanto a coluna se parece com um identificador único.

    Sem estatísticas (tabela sem ANALYZE), 0: o desempate fica pelo nome da
    tabela, só para o resultado ser sempre o mesmo.
    """
    if (
        column.stats is None
        or column.stats.estimated_distinct is None
        or not table.estimated_rows
    ):
        return 0.0
    return min(column.stats.estimated_distinct / table.estimated_rows, 1.0)
