"""Tabelas de metadados da aplicação (schema app).

Mudou algo aqui? Gere a migração e revise antes de aplicar:
    uv run alembic revision --autogenerate -m "descrição"
    uv run alembic upgrade head
"""

from datetime import datetime
from enum import StrEnum
from typing import Any, ClassVar

from sqlalchemy import (
    BigInteger,
    DateTime,
    Enum,
    ForeignKey,
    MetaData,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

APP_SCHEMA = "app"

# Nomes previsíveis para constraints e índices. Sem isso, o Postgres inventa
# nomes e as migrações que removem ou alteram uma constraint ficam frágeis.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(schema=APP_SCHEMA, naming_convention=NAMING_CONVENTION)
    type_annotation_map: ClassVar[dict[Any, Any]] = {
        datetime: DateTime(timezone=True),
        dict[str, Any]: JSONB,
        list[dict[str, Any]]: JSONB,
    }


class SourceKind(StrEnum):
    CSV = "csv"
    POSTGRES = "postgres"


class Source(Base):
    """Uma fonte de dados: um conjunto de tabelas que o usuário consulta."""

    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    # native_enum=False: grava como texto + CHECK. Incluir um valor novo é só
    # alterar o CHECK, sem o ALTER TYPE que o enum nativo do Postgres exige.
    kind: Mapped[SourceKind] = mapped_column(
        Enum(
            SourceKind,
            native_enum=False,
            create_constraint=True,
            length=20,
            values_callable=lambda kinds: [k.value for k in kinds],
        )
    )
    # Só para CSV: schema src_<nome> com as tabelas importadas
    schema_name: Mapped[str | None] = mapped_column(unique=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now()
    )

    imports: Mapped[list[SourceImport]] = relationship(
        back_populates="source",
        cascade="all, delete-orphan",
        order_by="SourceImport.version",
        passive_deletes=True,
        lazy="raise",
    )


class SourceImport(Base):
    """Histórico de importações de uma fonte de CSV. Os dados guardados são
    só os da versão mais recente; as anteriores ficam apenas registradas."""

    __tablename__ = "source_imports"
    __table_args__ = (UniqueConstraint("source_id", "version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # Sem index=True: o UNIQUE (source_id, version) já cria um índice que
    # começa por source_id e serve às buscas por fonte
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    version: Mapped[int]
    imported_at: Mapped[datetime] = mapped_column(server_default=func.now())
    total_bytes: Mapped[int] = mapped_column(BigInteger)
    # [{"file": "reclamacoes.csv", "table": "reclamacoes", "rows": 81113,
    #   "skipped_rows": 0, "encoding": "utf-8-sig", "delimiter": ";"}, ...]
    tables: Mapped[list[dict[str, Any]]]

    source: Mapped[Source] = relationship(back_populates="imports")
