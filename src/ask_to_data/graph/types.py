from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from ask_to_data.errors import ErrorKind, QueryError

ChartType = Literal["bar", "line", "scatter"]


class ChartSpec(BaseModel):
    """Um gráfico sobre as linhas do resultado. Não agrega: o SQL já agregou."""

    type: ChartType = Field(
        description="bar: comparar categorias; line: evolução no tempo; "
        "scatter: relação entre dois números."
    )
    x: str = Field(description="Coluna do resultado no eixo x.")
    y: str = Field(description="Coluna numérica do resultado no eixo y.")
    color: str | None = Field(
        default=None,
        description="Coluna opcional que separa as séries (ex.: uma linha por uf).",
    )
    title: str = Field(description="Título curto, em português.")


class AnswerOutput(BaseModel):
    """O que o nó "responder" pede ao LLM: o texto e os gráficos de uma vez."""

    answer: str = Field(
        description="Resposta à pergunta, em português, a partir do resultado."
    )
    charts: list[ChartSpec] = Field(
        default_factory=list,
        description="De 0 a 3 gráficos. Lista vazia se uma tabela basta.",
    )


class SQLOutput(BaseModel):
    """Consulta que responde à pergunta do usuário."""

    sql: str = Field(
        description="Uma única consulta SELECT em PostgreSQL, usando só as "
        "tabelas e colunas do catálogo."
    )
    explanation: str = Field(
        description="Em uma ou duas frases, em português, o que a consulta faz."
    )


@dataclass(frozen=True)
class ErrorInfo:
    """Erro como dado do estado do grafo (a exceção não fica no estado).

    Os nós capturam a exceção e devolvem um destes; o roteamento olha o kind.
    """

    kind: ErrorKind
    message: str

    @classmethod
    def from_error(cls, error: QueryError) -> ErrorInfo:
        return cls(kind=error.kind, message=error.message)

    @classmethod
    def infrastructure(cls, message: str) -> ErrorInfo:
        return cls(kind=ErrorKind.INFRASTRUCTURE, message=message)
