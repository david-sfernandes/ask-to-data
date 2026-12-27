"""Conexão somente leitura com os dados de uma fonte.

Cada tipo de fonte sabe abrir a sua (o "adapter" do plano). Quem consulta os
dados (catálogo hoje, executor depois) recebe a conexão pronta e não precisa
saber de onde ela vem.
"""

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg

from ask_to_data.config import Settings
from ask_to_data.db.models import Source, SourceKind


@contextmanager
def readonly_connection(
    settings: Settings, source: Source
) -> Iterator[psycopg.Connection]:
    """Abre uma conexão de leitura para a fonte e a fecha no fim do bloco.

    Fonte CSV: usuário somente leitura do .env, no banco da aplicação; ele só
    enxerga os schemas src_* (permissões dadas pelo importador).

    Uma conexão por operação, sem pool: localmente custa milissegundos. Se o
    executor precisar, um psycopg_pool por fonte entra aqui sem mudar quem chama.
    """
    match source.kind:
        case SourceKind.CSV:
            conninfo = settings.readonly_conninfo
        case SourceKind.POSTGRES:
            raise NotImplementedError("Fonte Postgres externa: etapa 6 do plano.")
    with psycopg.connect(conninfo) as conn:
        yield conn
