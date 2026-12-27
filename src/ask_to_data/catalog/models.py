"""O que o sistema sabe sobre a fonte ativa: o contrato do catálogo.

Produzido pela introspecção (introspect.py) e consumido pelo prompt de geração
de SQL (render.py), pelo validador (tabelas e colunas permitidas) e, no futuro,
pela interface. Nenhum desses consumidores fala com o banco para saber da
estrutura: todos leem daqui.

Pydantic porque o catálogo cruza uma fronteira: é salvo em JSONB e lido de
volta. Salvar é `catalog.model_dump(mode="json")`; carregar é
`Catalog.model_validate(dados)`, que também confere se o JSON ainda tem o
formato esperado.
"""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class _CatalogModel(BaseModel):
    # frozen: o catálogo é uma "foto" da fonte; ninguém altera depois de gerado.
    # extra="forbid": um campo desconhecido no JSON salvo é erro, não é ignorado
    # em silêncio (ex.: catálogo gravado por uma versão antiga do código).
    model_config = ConfigDict(frozen=True, extra="forbid")


class ColumnStats(_CatalogModel):
    """Estatísticas do pg_stats, calculadas pelo ANALYZE (amostra da tabela)."""

    estimated_distinct: int | None = None
    """Quantidade aproximada de valores distintos. None se o Postgres não estimou."""
    null_fraction: float | None = None
    """Proporção de nulos, de 0 a 1."""
    common_values: list[str] | None = None
    """Valores mais frequentes, do mais para o menos comum. Só em colunas de
    texto e só se a fonte permitir (opção de privacidade). None = não coletado;
    [] = coletado, mas sem valores repetidos o bastante."""
    common_values_complete: bool = False
    """True se common_values tem TODOS os valores da coluna (ex.: as 27 UFs).
    Com a lista completa, o LLM sabe que não existe outro valor possível."""
    min_value: str | None = None
    """Menor valor visto na amostra do ANALYZE, como texto ("2025-01-01", "0.5").
    Só em colunas de número e data, e só se a fonte permitir valores. É
    aproximado: uma linha fora da amostra pode ter um valor menor."""
    max_value: str | None = None
    """Maior valor visto na amostra (mesmas regras de min_value)."""


class Column(_CatalogModel):
    name: str
    data_type: str
    """Tipo como o Postgres informa ('bigint', 'text', 'character varying'...).
    Texto livre, e não o ColumnType do parser: um banco externo tem tipos que
    o CSV nunca gera (uuid, jsonb, arrays)."""
    nullable: bool
    description: str | None = None
    """COMMENT da coluna. No CSV, é o cabeçalho original ('Mês' para 'mes')."""
    stats: ColumnStats | None = None
    """None se a tabela nunca passou por ANALYZE."""


class Table(_CatalogModel):
    name: str
    description: str | None = None
    """COMMENT da tabela, se houver."""
    estimated_rows: int | None = None
    """Linhas aproximadas (pg_class.reltuples). None se nunca passou por ANALYZE."""
    columns: list[Column]

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)


class RelationKind(StrEnum):
    FOREIGN_KEY = "foreign_key"
    """Chave estrangeira declarada no banco: certeza."""
    INFERRED = "inferred"
    """Mesmo nome e tipo em tabelas diferentes (relations.py): sugestão."""


class ColumnRef(_CatalogModel):
    table: str
    column: str

    def __str__(self) -> str:
        return f"{self.table}.{self.column}"


class Relation(_CatalogModel):
    """De onde parte (lado "muitos", que guarda a referência) para onde aponta."""

    source: ColumnRef
    target: ColumnRef
    kind: RelationKind


class Catalog(_CatalogModel):
    schema_name: str
    """Schema introspectado. Não pode se chamar 'schema': o BaseModel do
    Pydantic já tem um método antigo com esse nome, e o campo o esconderia."""
    tables: list[Table]
    relations: list[Relation] = Field(default_factory=list)
    include_values: bool
    """Se common_values foi coletado. Fica registrado para o catálogo dizer,
    sozinho, se foi gerado com ou sem a opção de privacidade."""
    generated_at: datetime

    def table(self, name: str) -> Table | None:
        return next((t for t in self.tables if t.name == name), None)
