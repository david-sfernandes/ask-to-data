"""Pedidos de cadastro de fonte: o que cada tipo precisa para ser adicionado.

O service recebe um destes e decide o caminho pelo tipo (match), em vez de um
campo "tipo" + dicionário de detalhes: o checker sabe quais campos existem em
cada caso, e um nome de campo errado é erro no editor, não em execução.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, SecretStr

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


class PostgresSourceRequest(BaseModel):
    """Pydantic: são valores digitados pelo usuário, que precisam ser validados
    e convertidos (porta "5432" → 5432). A senha é SecretStr para não aparecer
    em logs nem em repr()."""

    name: str
    host: str
    port: int = 5432
    database: str
    user: str
    password: SecretStr


type SourceRequest = CSVSourceRequest | PostgresSourceRequest
