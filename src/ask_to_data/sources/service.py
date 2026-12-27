from collections.abc import Sequence

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from ask_to_data.db.models import Source, SourceKind
from ask_to_data.sources.csv.schema import drop_source_schema
from ask_to_data.sources.errors import SourceNotFoundError


class SourceService:
    engine: Engine

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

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
