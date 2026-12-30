"""Pedidos de cadastro de fonte: o que cada tipo precisa para ser adicionado.

O service recebe um destes e decide o caminho pelo tipo (match), em vez de um
campo "tipo" + dicionário de detalhes: o checker sabe quais campos existem em
cada caso, e um nome de campo errado é erro no editor, não em execução.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator

from ask_to_data.sources.csv.types import CSVFile


@dataclass(frozen=True)
class CSVSourceRequest:
    """Dataclass, não Pydantic: os arquivos são objetos abertos (BinaryIO), que
    o Pydantic não sabe validar, e quem os cria é o nosso código (CLI ou upload
    do Streamlit), não texto digitado. O nome é validado pelo importador."""

    name: str
    files: Sequence[CSVFile]
    include_values: bool = True
    """Mandar ao LLM valores de exemplo das colunas (ex.: as UFs que existem).
    Desligue se os dados forem sensíveis: aí só a estrutura sai do banco."""


# Valores aceitos pelo libpq; "prefer" tenta SSL e aceita sem
type SSLMode = Literal[
    "disable", "allow", "prefer", "require", "verify-ca", "verify-full"
]


class PostgresSourceRequest(BaseModel):
    """Pydantic: são valores digitados pelo usuário, que precisam ser validados
    e convertidos (porta "5432" → 5432). A senha é SecretStr para não aparecer
    em logs nem em repr()."""

    name: str
    host: str = Field(min_length=1)
    port: int = Field(default=5432, ge=1, le=65535)
    database: str = Field(min_length=1)
    user: str = Field(min_length=1)
    password: SecretStr
    schema_name: str = Field(default="public", min_length=1)
    """Um schema por fonte: só as tabelas dele vão para o catálogo."""
    sslmode: SSLMode = "prefer"
    include_values: bool = False
    """Desligado por padrão: num banco externo, os valores podem ser sensíveis
    e o usuário decide se eles vão para o LLM."""

    @field_validator("name", "host", "database", "user", "schema_name")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


type SourceRequest = CSVSourceRequest | PostgresSourceRequest


@dataclass(frozen=True)
class ConnectResult:
    """Resultado do cadastro de uma fonte Postgres externa."""

    source_id: int
    source_name: str
    schema: str
    tables: list[str]
    write_privileges: bool
    """A credencial pode gravar em alguma tabela do schema. Só um aviso: o
    validador e a transação READ ONLY garantem que nada é gravado."""
