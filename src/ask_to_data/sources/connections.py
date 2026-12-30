"""Conexão somente leitura com os dados de uma fonte.

Cada tipo de fonte sabe abrir a sua (o "adapter" do plano). Quem consulta os
dados (catálogo e executor) recebe a conexão pronta e não precisa saber de
onde ela vem.
"""

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.conninfo import make_conninfo
from pydantic import SecretStr

from ask_to_data.config import Settings
from ask_to_data.db.models import Source, SourceConnection, SourceKind
from ask_to_data.errors import ExternalConnectionError
from ask_to_data.query.executor import TIMEOUT_SECONDS
from ask_to_data.sources.secrets import decrypt_password

CONNECT_TIMEOUT_SECONDS = 5


@contextmanager
def readonly_connection(
    settings: Settings, source: Source
) -> Iterator[psycopg.Connection]:
    """Abre uma conexão de leitura para a fonte e a fecha no fim do bloco.

    Fonte CSV: usuário somente leitura do .env, no banco da aplicação; ele só
    enxerga os schemas src_* (permissões dadas pelo importador).
    Fonte Postgres: credencial cadastrada pelo usuário, que pode ter mais que
    leitura; ver external_conninfo.

    Uma conexão por operação, sem pool: localmente custa milissegundos.
    """
    match source.kind:
        case SourceKind.CSV:
            with psycopg.connect(settings.readonly_conninfo) as conn:
                yield conn
        case SourceKind.POSTGRES:
            connection = source.connection  # carregada pelo service
            if connection is None:
                raise ExternalConnectionError(
                    f"A fonte '{source.name}' não tem dados de conexão."
                )
            with connect_external(stored_conninfo(settings, connection)) as conn:
                yield conn


def stored_conninfo(settings: Settings, connection: SourceConnection) -> str:
    return external_conninfo(
        host=connection.host,
        port=connection.port,
        database=connection.database,
        user=connection.username,
        password=decrypt_password(settings, connection.password_encrypted),
        sslmode=connection.sslmode,
    )


def external_conninfo(
    *, host: str, port: int, database: str, user: str, password: SecretStr, sslmode: str
) -> str:
    """String de conexão para um Postgres externo.

    As opções da sessão são uma camada a mais, não a principal: o executor já
    abre transação READ ONLY com timeout. Aqui elas valem também para o que
    roda fora dele (a introspecção do catálogo).
    """
    return make_conninfo(
        host=host,
        port=port,
        dbname=database,
        user=user,
        password=password.get_secret_value(),
        sslmode=sslmode,
        connect_timeout=CONNECT_TIMEOUT_SECONDS,
        application_name="ask-to-data",
        options=(
            "-c default_transaction_read_only=on "
            f"-c statement_timeout={TIMEOUT_SECONDS}s"
        ),
    )


@contextmanager
def connect_external(conninfo: str) -> Iterator[psycopg.Connection]:
    """psycopg.connect com a falha de conexão traduzida para o usuário."""
    try:
        conn = psycopg.connect(conninfo)
    except psycopg.OperationalError as error:
        raise ExternalConnectionError(connection_message(error)) from error
    with conn:
        yield conn


def connection_message(error: psycopg.OperationalError) -> str:
    """Mensagem amigável para a falha de conexão, sem a senha.

    O texto do libpq não traz a senha, mas pode ser longo e técnico; a primeira
    linha basta como detalhe.
    """
    detail = str(error).strip().splitlines()[0] if str(error).strip() else ""
    lowered = detail.lower()
    if "password authentication failed" in lowered or "autenticação" in lowered:
        reason = "usuário ou senha incorretos"
    elif "does not exist" in lowered and "database" in lowered:
        reason = "o banco informado não existe"
    elif "timeout" in lowered or "timed out" in lowered:
        reason = "o servidor não respondeu a tempo"
    elif (
        "connection refused" in lowered
        or "could not translate host name" in lowered
        or "no route to host" in lowered
    ):
        reason = "o servidor não foi encontrado ou recusou a conexão"
    else:
        reason = "falha ao conectar"
    return f"Não foi possível conectar ao banco: {reason}. ({detail})"
