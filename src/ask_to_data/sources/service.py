from collections.abc import Sequence
from typing import overload

import psycopg
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from ask_to_data.catalog.introspect import introspect
from ask_to_data.catalog.models import Catalog
from ask_to_data.catalog.relations import with_inferred_relations
from ask_to_data.catalog.store import load_catalog, save_catalog
from ask_to_data.config import Settings
from ask_to_data.db.models import Source, SourceConnection, SourceImport, SourceKind
from ask_to_data.errors import ExternalConnectionError, SourceError, SourceNotFoundError
from ask_to_data.sources.connections import (
    connect_external,
    external_conninfo,
    readonly_connection,
)
from ask_to_data.sources.csv.importer import import_csv_source
from ask_to_data.sources.csv.parser import normalize_identifier
from ask_to_data.sources.csv.schema import drop_source_schema
from ask_to_data.sources.csv.types import ImportResult
from ask_to_data.sources.secrets import encrypt_password
from ask_to_data.sources.types import (
    ConnectResult,
    CSVSourceRequest,
    PostgresSourceRequest,
    SourceRequest,
)

# Alguma tabela do schema aceita escrita com esta credencial? Só para o aviso
_WRITE_PRIVILEGES_SQL = """
SELECT EXISTS (
    SELECT 1 FROM information_schema.tables t
    WHERE t.table_schema = %s
      AND has_table_privilege(
          format('%%I.%%I', t.table_schema, t.table_name), 'INSERT,UPDATE,DELETE'
      )
)
"""

_SCHEMA_EXISTS_SQL = "SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = %s)"


class SourceService:
    engine: Engine
    settings: Settings

    def __init__(self, engine: Engine, settings: Settings) -> None:
        self.engine = engine
        self.settings = settings

    def list_sources(self) -> Sequence[Source]:
        with Session(self.engine) as session:
            query = (
                select(Source)
                .options(selectinload(Source.connection))
                .order_by(Source.name)
            )
            return session.scalars(query).all()

    def delete_source(self, source_id: int) -> None:
        with Session(self.engine) as session, session.begin():
            source = session.get(Source, source_id, with_for_update=True)
            if source is None:
                raise SourceNotFoundError(source_id)
            if source.kind == SourceKind.CSV and source.schema_name:
                drop_source_schema(session, source.schema_name)
            session.delete(source)

    def get_source(self, source_id: int) -> Source:
        with Session(self.engine) as session:
            # A conexão (fonte Postgres) vem junto: readonly_connection precisa
            # dela depois que a sessão fechou
            source = session.get(
                Source, source_id, options=[selectinload(Source.connection)]
            )
            if source is None:
                raise SourceNotFoundError(source_id)
            return source

    @overload
    def add_source(self, request: CSVSourceRequest) -> ImportResult: ...
    @overload
    def add_source(self, request: PostgresSourceRequest) -> ConnectResult: ...
    def add_source(self, request: SourceRequest) -> ImportResult | ConnectResult:
        match request:
            case CSVSourceRequest():
                return self._add_csv_source(request)
            case PostgresSourceRequest():
                return self._add_postgres_source(request)

    def get_catalog(self, source_id: int) -> Catalog:
        """Catálogo salvo da fonte; gera na hora se a fonte ainda não tiver um."""
        with Session(self.engine) as session:
            if session.get(Source, source_id) is None:
                raise SourceNotFoundError(source_id)
            catalog = load_catalog(session, source_id)

        if catalog is None:
            # Fonte importada antes do catálogo existir, ou geração que falhou
            # depois do commit da importação (ver _add_csv_source)
            return self.refresh_catalog(source_id)
        return catalog

    def refresh_catalog(self, source_id: int) -> Catalog:
        """Lê de novo a estrutura da fonte no banco e substitui o catálogo salvo."""
        source = self.get_source(source_id)
        schema = source_schema(source)

        # Conexão de leitura, não a do app: o catálogo mostra só o que o SQL
        # gerado vai conseguir consultar (catalog/introspect.py)
        with readonly_connection(self.settings, source) as conn:
            catalog = _introspect(conn, schema, include_values=source.include_values)
        catalog = with_inferred_relations(catalog)

        with Session(self.engine) as session, session.begin():
            version = session.scalar(
                select(func.max(SourceImport.version)).where(
                    SourceImport.source_id == source_id
                )
            )
            save_catalog(session, source_id, catalog, import_version=version)
        return catalog

    def _add_csv_source(self, request: CSVSourceRequest) -> ImportResult:
        result = import_csv_source(
            self.engine,
            request.name,
            request.files,
            readonly_role=self.settings.readonly_db_user,
            max_bytes=self.settings.max_source_bytes,
            include_values=request.include_values,
        )
        self.refresh_catalog(result.source_id)
        return result

    def _add_postgres_source(self, request: PostgresSourceRequest) -> ConnectResult:
        """Testa a conexão, lê a estrutura e só então grava a fonte.

        Qualquer falha antes do commit não deixa nada no banco da aplicação.
        """
        if not any(char.isalnum() for char in request.name):
            raise SourceError("Informe um nome para a fonte.")
        name = normalize_identifier(request.name)
        schema = request.schema_name
        # Antes de conectar: sem chave, não adianta testar a conexão
        password_encrypted = encrypt_password(self.settings, request.password)

        conninfo = external_conninfo(
            host=request.host,
            port=request.port,
            database=request.database,
            user=request.user,
            password=request.password,
            sslmode=request.sslmode,
        )
        with connect_external(conninfo) as conn:
            _check_schema(conn, schema)
            catalog = _introspect(conn, schema, include_values=request.include_values)
            row = conn.execute(_WRITE_PRIVILEGES_SQL, (schema,)).fetchone()
            write_privileges = bool(row and row[0])
        catalog = with_inferred_relations(catalog)

        try:
            with Session(self.engine) as session, session.begin():
                source = Source(
                    name=name,
                    kind=SourceKind.POSTGRES,
                    include_values=request.include_values,
                )
                source.connection = SourceConnection(
                    host=request.host,
                    port=request.port,
                    database=request.database,
                    username=request.user,
                    password_encrypted=password_encrypted,
                    schema_name=schema,
                    sslmode=request.sslmode,
                )
                session.add(source)
                session.flush()  # gera o id para o catálogo
                save_catalog(session, source.id, catalog, import_version=None)
                source_id = source.id
        except IntegrityError as error:  # nome único
            raise SourceError(
                f"Já existe uma fonte '{name}'. Escolha outro nome ou exclua a antiga."
            ) from error

        return ConnectResult(
            source_id=source_id,
            source_name=name,
            schema=schema,
            tables=[t.name for t in catalog.tables],
            write_privileges=write_privileges,
        )


def source_schema(source: Source) -> str:
    """O schema que a fonte enxerga: src_* do CSV ou o escolhido no cadastro."""
    if source.schema_name is not None:
        return source.schema_name
    if source.connection is not None:
        return source.connection.schema_name
    raise SourceError(f"A fonte '{source.name}' não tem schema definido.")


def _check_schema(conn: psycopg.Connection, schema: str) -> None:
    try:
        exists = conn.execute(_SCHEMA_EXISTS_SQL, (schema,)).fetchone()
        tables = conn.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema = %s",
            (schema,),
        ).fetchone()
    except psycopg.Error as error:
        raise ExternalConnectionError(
            f"Erro ao ler a estrutura do banco: {error}"
        ) from error
    if not (exists and exists[0]):
        raise ExternalConnectionError(f"O schema '{schema}' não existe nesse banco.")
    if not (tables and tables[0]):
        raise ExternalConnectionError(
            f"O schema '{schema}' não tem tabelas que este usuário consiga ler. "
            "Confira o schema e as permissões (GRANT SELECT)."
        )


def _introspect(
    conn: psycopg.Connection, schema: str, *, include_values: bool
) -> Catalog:
    # Banco externo: versão ou permissões diferentes podem quebrar a leitura
    try:
        return introspect(conn, schema, include_values=include_values)
    except psycopg.Error as error:
        raise ExternalConnectionError(
            f"Erro ao ler a estrutura do banco: {error}"
        ) from error
