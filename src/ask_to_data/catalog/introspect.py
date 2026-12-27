"""Introspecção: lê do Postgres a estrutura e as estatísticas de um schema.

Deve rodar com a conexão de LEITURA da fonte (sources/connections.py): o
information_schema e o pg_stats só mostram o que esse usuário pode consultar,
então o catálogo traz exatamente o que o SQL gerado vai conseguir usar.

Quatro consultas, cada uma para o schema inteiro (não uma por tabela):
1. colunas         information_schema.columns + col_description (COMMENT)
2. tabelas         pg_class: linhas aproximadas e COMMENT da tabela
3. estatísticas    pg_stats: distintos, nulos, valores frequentes (do ANALYZE)
4. chaves          pg_constraint: chaves estrangeiras declaradas
"""

from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime

import psycopg

from ask_to_data.catalog.models import (
    Catalog,
    Column,
    ColumnRef,
    ColumnStats,
    Relation,
    RelationKind,
    Table,
)

# Valores frequentes só em colunas de texto: em número e data, uma lista de
# valores ajuda pouco o LLM (ele filtra por faixa, não por valor exato)
TEXT_TYPES = {"text", "character varying", "character"}
# Acima disso a lista não ajuda (ex.: cidade, com ~2.500 valores) e só ocupa
# espaço no prompt
MAX_DISTINCT_FOR_VALUES = 200
# Tamanho máximo da lista por coluna
MAX_VALUES = 30
# Tipos que ganham mínimo e máximo ("dados de 2019-01 a 2025-12"), e como
# comparar os valores, que o pg_stats entrega como texto: número por float
# (como texto, "10" < "9"); data e hora em ISO, que ordenam certo como texto
NUMBER_TYPES = {
    "smallint",
    "integer",
    "bigint",
    "numeric",
    "real",
    "double precision",
}
DATE_TYPES = {
    "date",
    "timestamp without time zone",
    "timestamp with time zone",
}

_COLUMNS_SQL = """
SELECT c.table_name, c.column_name, c.data_type, c.is_nullable = 'YES',
       col_description(
           format('%%I.%%I', c.table_schema, c.table_name)::regclass,
           c.ordinal_position
       )
FROM information_schema.columns c
WHERE c.table_schema = %s
ORDER BY c.table_name, c.ordinal_position
"""

# relkind: r = tabela, p = tabela particionada, v = view, m = view materializada
_TABLES_SQL = """
SELECT c.relname, c.reltuples, obj_description(c.oid, 'pg_class')
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm')
"""

# most_common_vals e histogram_bounds são do tipo anyarray: ::text::text[] os
# transforma em lista de texto. Sem a opção de valores, nem são lidos (vêm
# NULL): os dados não saem do banco, em vez de saírem e serem descartados.
# histogram_bounds: valores da amostra em ordem, SEM os que estão em
# most_common_vals; o mínimo e o máximo saem dos dois juntos.
# DISTINCT ON + inherited DESC: em tabela particionada há duas linhas por
# coluna; fica a que considera a tabela inteira.
_STATS_SQL = """
SELECT DISTINCT ON (tablename, attname)
       tablename, attname, n_distinct, null_frac,
       CASE WHEN %(include_values)s THEN most_common_vals::text::text[] END,
       CASE WHEN %(include_values)s THEN histogram_bounds::text::text[] END
FROM pg_stats
WHERE schemaname = %(schema)s
ORDER BY tablename, attname, inherited DESC
"""

# Uma linha por par de colunas: chave composta (a, b) → (x, y) vira duas linhas
_FOREIGN_KEYS_SQL = """
SELECT src.relname, src_att.attname, tgt.relname, tgt_att.attname
FROM pg_constraint con
JOIN pg_class src ON src.oid = con.conrelid
JOIN pg_namespace n ON n.oid = src.relnamespace
JOIN pg_class tgt ON tgt.oid = con.confrelid
CROSS JOIN LATERAL unnest(con.conkey, con.confkey) AS k(src_attnum, tgt_attnum)
JOIN pg_attribute src_att
  ON src_att.attrelid = con.conrelid AND src_att.attnum = k.src_attnum
JOIN pg_attribute tgt_att
  ON tgt_att.attrelid = con.confrelid AND tgt_att.attnum = k.tgt_attnum
WHERE con.contype = 'f' AND n.nspname = %s
ORDER BY src.relname, src_att.attname
"""


def introspect(
    conn: psycopg.Connection, schema: str, *, include_values: bool
) -> Catalog:
    """Monta o catálogo do schema. As relações inferidas ficam para relations.py."""
    table_info = _read_tables(conn, schema)
    stats = _read_stats(conn, schema, include_values, table_info)

    columns_by_table: dict[str, list[Column]] = defaultdict(list)
    for table, name, data_type, nullable, description in conn.execute(
        _COLUMNS_SQL, (schema,)
    ):
        columns_by_table[table].append(
            Column(
                name=name,
                data_type=data_type,
                nullable=nullable,
                description=description,
                stats=_column_stats(
                    stats.get((table, name)), data_type, include_values
                ),
            )
        )

    # As tabelas vêm das colunas visíveis: uma tabela sem permissão de leitura
    # aparece no pg_class, mas não no information_schema, e fica de fora
    tables = [
        Table(
            name=name,
            description=table_info.get(name, (None, None))[1],
            estimated_rows=table_info.get(name, (None, None))[0],
            columns=columns,
        )
        for name, columns in columns_by_table.items()
    ]
    visible = set(columns_by_table)
    return Catalog(
        schema_name=schema,
        tables=tables,
        relations=[
            r
            for r in _read_foreign_keys(conn, schema)
            if r.source.table in visible and r.target.table in visible
        ],
        include_values=include_values,
        generated_at=datetime.now(UTC),
    )


# --- leitura -----------------------------------------------------------------

# (distintos estimados, fração de nulos, valores frequentes, histograma)
type _RawStats = tuple[int | None, float | None, list[str] | None, list[str] | None]


def _read_tables(
    conn: psycopg.Connection, schema: str
) -> dict[str, tuple[int | None, str | None]]:
    """Tabela → (linhas aproximadas, COMMENT)."""
    result: dict[str, tuple[int | None, str | None]] = {}
    for name, reltuples, description in conn.execute(_TABLES_SQL, (schema,)):
        # -1: a tabela nunca passou por ANALYZE, então não há estimativa
        rows = None if reltuples is None or reltuples < 0 else round(reltuples)
        result[name] = (rows, description)
    return result


def _read_stats(
    conn: psycopg.Connection,
    schema: str,
    include_values: bool,
    table_info: dict[str, tuple[int | None, str | None]],
) -> dict[tuple[str, str], _RawStats]:
    """(tabela, coluna) → estatísticas brutas do pg_stats."""
    result: dict[tuple[str, str], _RawStats] = {}
    params = {"schema": schema, "include_values": include_values}
    for table, column, n_distinct, null_frac, common, bounds in conn.execute(
        _STATS_SQL, params
    ):
        rows = table_info.get(table, (None, None))[0]
        result[(table, column)] = (
            _estimated_distinct(n_distinct, rows),
            null_frac,
            common,
            bounds,
        )
    return result


def _read_foreign_keys(conn: psycopg.Connection, schema: str) -> list[Relation]:
    return [
        Relation(
            source=ColumnRef(table=src_table, column=src_column),
            target=ColumnRef(table=tgt_table, column=tgt_column),
            kind=RelationKind.FOREIGN_KEY,
        )
        for src_table, src_column, tgt_table, tgt_column in conn.execute(
            _FOREIGN_KEYS_SQL, (schema,)
        )
    ]


# --- regras ------------------------------------------------------------------


def _estimated_distinct(n_distinct: float | None, rows: int | None) -> int | None:
    """Converte o n_distinct do pg_stats numa quantidade.

    Positivo: já é a quantidade (uf: 27). Negativo: é uma fração das linhas,
    usada quando o Postgres acha que os distintos crescem com a tabela
    (-1 = todos distintos, -0.5 = metade das linhas). Sem saber as linhas, não
    dá para converter.
    """
    if n_distinct is None:
        return None
    if n_distinct >= 0:
        return round(n_distinct)
    return None if rows is None else round(-n_distinct * rows)


def _column_stats(
    raw: _RawStats | None, data_type: str, include_values: bool
) -> ColumnStats | None:
    if raw is None:  # tabela sem ANALYZE
        return None
    distinct, null_fraction, common, bounds = raw

    values: list[str] | None = None
    complete = False
    eligible = (
        include_values
        and data_type in TEXT_TYPES
        and distinct is not None
        and distinct <= MAX_DISTINCT_FOR_VALUES
    )
    if eligible:
        # common None aqui = coluna sem valores repetidos o bastante
        values = (common or [])[:MAX_VALUES]
        # O ANALYZE guardou todos os valores que existem: a lista é o domínio
        # inteiro da coluna (ex.: as 27 UFs), não só os mais comuns
        complete = (
            common is not None
            and distinct is not None
            and len(common) >= distinct
            and len(values) == len(common)
        )

    # Sem a opção de valores, common e bounds já vêm None da consulta
    low, high = _value_range(data_type, [*(common or []), *(bounds or [])])

    return ColumnStats(
        estimated_distinct=distinct,
        null_fraction=null_fraction,
        common_values=values,
        common_values_complete=complete,
        min_value=low,
        max_value=high,
    )


def _value_range(data_type: str, values: list[str]) -> tuple[str | None, str | None]:
    """Menor e maior valor da amostra, para colunas de número e data."""
    key: Callable[[str], float | str]
    if data_type in NUMBER_TYPES:
        key = float  # "NaN" vira nan, que nunca é menor nem maior: fica de fora
        values = [v for v in values if v.lower() != "nan"]
    elif data_type in DATE_TYPES:
        key = str
        # 'infinity' e '-infinity' são datas válidas no Postgres, mas não
        # ordenam como texto; um intervalo "até infinity" também não ajuda
        values = [v for v in values if v[:1].isdigit()]
    else:
        return None, None
    if not values:
        return None, None
    return min(values, key=key), max(values, key=key)
