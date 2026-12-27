from collections.abc import Sequence

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from ask_to_data.config import Settings
from ask_to_data.db.models import Source, SourceKind
from ask_to_data.sources.csv.importer import import_csv_source
from ask_to_data.sources.csv.schema import drop_source_schema
from ask_to_data.sources.csv.types import ImportResult
from ask_to_data.sources.errors import SourceNotFoundError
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

    def _add_csv_source(self, request: CSVSourceRequest) -> ImportResult:
        return import_csv_source(
            self.engine,
            request.name,
            request.files,
            readonly_role=self.settings.readonly_db_user,
            max_bytes=self.settings.max_source_bytes,
        )

    def _add_postgres_source(self, request: PostgresSourceRequest) -> ImportResult:
        raise NotImplementedError()
