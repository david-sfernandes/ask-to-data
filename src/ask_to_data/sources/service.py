from collections.abc import Sequence

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from ask_to_data.catalog.introspect import introspect
from ask_to_data.catalog.models import Catalog
from ask_to_data.catalog.relations import with_inferred_relations
from ask_to_data.catalog.store import load_catalog, save_catalog
from ask_to_data.config import Settings
from ask_to_data.db.models import Source, SourceImport, SourceKind
from ask_to_data.errors.SourceNotFoundError import SourceNotFoundError
from ask_to_data.sources.connections import readonly_connection
from ask_to_data.sources.csv.importer import import_csv_source
from ask_to_data.sources.csv.schema import drop_source_schema
from ask_to_data.sources.csv.types import ImportResult
from ask_to_data.sources.types import (
    CSVSourceRequest,
    PostgresSourceRequest,
    SourceRequest,
)


class SourceService:
    engine: Engine
    settings: Settings

    def __init__(self, engine: Engine, settings: Settings) -> None:
        self.engine = engine
        self.settings = settings

    def list_sources(self) -> Sequence[Source]:
        with Session(self.engine) as session:
            return session.scalars(select(Source).order_by(Source.name)).all()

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
            source = session.get(Source, source_id)
            if source is None:
                raise SourceNotFoundError(source_id)
            return source

    def add_source(self, request: SourceRequest) -> ImportResult:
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
        if source.schema_name is None:
            raise NotImplementedError("Catálogo de fonte Postgres externa: etapa 6.")

        # Conexão de leitura, não a do app: o catálogo mostra só o que o SQL
        # gerado vai conseguir consultar (catalog/introspect.py)
        with readonly_connection(self.settings, source) as conn:
            catalog = introspect(
                conn, source.schema_name, include_values=source.include_values
            )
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

    def _add_postgres_source(self, request: PostgresSourceRequest) -> ImportResult:
        raise NotImplementedError("Fonte Postgres externa: etapa 6 do plano.")
