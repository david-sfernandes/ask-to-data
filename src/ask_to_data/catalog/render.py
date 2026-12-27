"""Catálogo → texto do prompt: o que o LLM lê para escrever o SQL.

Formato DDL (CREATE TABLE) com comentários. LLMs viram muito DDL no treino:
copiam nomes e tipos dele com precisão. O que não cabe no DDL vai no
comentário de cada coluna:

    -- reclamacoes: ~81113 linhas
    CREATE TABLE src_anatel.reclamacoes (
      uf text,  -- "UF"; valores: 'SP', 'MG', 'RJ', ...
      marca text,  -- "Marca"; 149 distintos; mais comuns: 'CLARO', ...
      dataextracao date,  -- "DataExtracao"; de 2025-02-03 a 2025-02-03
    );

Só descreve a fonte. As regras de como escrever o SQL (palavras reservadas,
somar colunas de quantidade, LIMIT etc.) ficam no prompt do nó que gera o SQL.
"""

import re
from collections.abc import Collection

from ask_to_data.catalog.models import Catalog, Column, Relation, RelationKind, Table

# Valor muito longo (texto livre) não ajuda o LLM a filtrar e ocupa o prompt
MAX_VALUE_LENGTH = 80
# A partir disso a coluna é marcada como "geralmente vazia"
MOSTLY_NULL = 0.5

_SIMPLE_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]*")


def render_catalog(catalog: Catalog, *, tables: Collection[str] | None = None) -> str:
    """Texto do catálogo. `tables` limita a algumas tabelas (padrão: todas)."""
    selected = [t for t in catalog.tables if tables is None or t.name in tables]
    names = {t.name for t in selected}

    parts = [_header(catalog)]
    parts.extend(_render_table(catalog.schema_name, t) for t in selected)
    relations = [
        r for r in catalog.relations if {r.source.table, r.target.table} <= names
    ]
    if relations:
        parts.append(_render_relations(relations))
    return "\n\n".join(parts) + "\n"


def _header(catalog: Catalog) -> str:
    # Sem a opção de valores ainda há contagens (distintos), também da amostra
    what = "Contagens, valores e intervalos" if catalog.include_values else "Contagens"
    return (
        f"-- Schema {catalog.schema_name}\n"
        f"-- {what} vêm de uma amostra e podem diferir um pouco do real."
    )


def _render_table(schema: str, table: Table) -> str:
    title = f"-- {table.name}"
    if table.estimated_rows is not None:
        title += f": ~{table.estimated_rows} linhas"
    lines = [title]
    if table.description:
        lines.append(f"-- {_one_line(table.description)}")

    lines.append(f"CREATE TABLE {_identifier(schema)}.{_identifier(table.name)} (")
    for index, column in enumerate(table.columns):
        comma = "," if index < len(table.columns) - 1 else ""
        line = f"  {_identifier(column.name)} {column.data_type}{comma}"
        if notes := _column_notes(column):
            line += f"  -- {'; '.join(notes)}"
        lines.append(line)
    lines.append(");")
    return "\n".join(lines)


def _column_notes(column: Column) -> list[str]:
    notes: list[str] = []
    # Em CSV, a descrição é o cabeçalho original ("Mês" para a coluna mes);
    # repetir o próprio nome ("UF" para uf) não acrescenta nada
    if column.description and column.description.casefold() != column.name:
        notes.append(f'"{_one_line(column.description)}"')

    stats = column.stats
    if stats is None:
        return notes

    # Valor com quebra de linha sai da lista em vez de ser alterado: o LLM
    # copia o literal para o WHERE, e um valor "quase igual" não acha nada
    values = [
        v
        for v in stats.common_values or []
        if len(v) <= MAX_VALUE_LENGTH and "\n" not in v and "\r" not in v
    ]
    listed = ", ".join(_literal(v) for v in values)
    low, high = stats.min_value, stats.max_value
    if low is not None and low == high:
        # Um valor só (ex.: ano 2025): diz o período dos dados de cara
        notes.append(f"sempre {low}")
    elif stats.common_values_complete and values:
        # A lista é o domínio inteiro: a contagem de distintos seria redundante
        notes.append(f"valores: {listed}")
    else:
        if (distinct := stats.estimated_distinct) is not None:
            notes.append(f"{distinct} distinto{'' if distinct == 1 else 's'}")
        if values:
            notes.append(f"mais comuns: {listed}")
        if low is not None and high is not None:
            notes.append(f"de {low} a {high}")
    if stats.null_fraction is not None and stats.null_fraction >= MOSTLY_NULL:
        notes.append(f"geralmente vazia ({stats.null_fraction:.0%} nulos)")
    return notes


def _render_relations(relations: list[Relation]) -> str:
    lines = ["-- Relações para JOIN:"]
    for relation in relations:
        kind = (
            "chave estrangeira"
            if relation.kind == RelationKind.FOREIGN_KEY
            else "inferida pelo nome, confira antes de usar"
        )
        lines.append(f"--   {relation.source} = {relation.target} ({kind})")
    return "\n".join(lines)


# --- formatação ----------------------------------------------------------------


def _identifier(name: str) -> str:
    """Nome como o SQL precisa escrever: entre aspas se tiver maiúscula,
    espaço ou acento (comum em banco externo). Palavras reservadas ficam com
    a regra do prompt (decisão 11)."""
    if _SIMPLE_IDENTIFIER.fullmatch(name):
        return name
    return '"' + name.replace('"', '""') + '"'


def _literal(value: str) -> str:
    """Valor como literal SQL ('Qualidade, funcionamento e reparo'): o LLM
    copia direto para o WHERE, e vírgulas dentro do valor não confundem."""
    return "'" + value.replace("'", "''") + "'"


def _one_line(text: str) -> str:
    # Uma quebra de linha encerraria o comentário SQL no meio
    return " ".join(text.split())
