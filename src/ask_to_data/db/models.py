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
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from ask_to_data.errors import ErrorKind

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
    # Opção de privacidade: o catálogo inclui os valores mais frequentes das
    # colunas (ex.: CLARO, VIVO, TIM) e eles vão para o prompt do LLM.
    # Padrão desligado no banco: quem cria a fonte decide ligar.
    include_values: Mapped[bool] = mapped_column(server_default=false())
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
    # Só para Postgres externo. lazy="raise": quem precisa carrega com
    # selectinload (o service faz isso), sem consulta escondida
    connection: Mapped[SourceConnection | None] = relationship(
        back_populates="source",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
    )


class SourceConnection(Base):
    """Como conectar numa fonte Postgres externa (1:1 com Source).

    Tabela à parte para não encher sources de colunas que só valem para um tipo.
    O usuário de leitura não tem acesso ao schema app (decisão 7): o SQL gerado
    pelo LLM não consegue ler estas credenciais.
    """

    __tablename__ = "source_connections"

    source_id: Mapped[int] = mapped_column(
        ForeignKey("sources.id", ondelete="CASCADE"), primary_key=True
    )
    host: Mapped[str]
    port: Mapped[int]
    database: Mapped[str]
    username: Mapped[str]
    password_encrypted: Mapped[str]
    """Senha criptografada com SOURCES_SECRET_KEY (sources/secrets.py)."""
    schema_name: Mapped[str]
    """O schema que a fonte enxerga: um por fonte."""
    sslmode: Mapped[str] = mapped_column(server_default="prefer")

    source: Mapped[Source] = relationship(back_populates="connection")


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


class SourceCatalog(Base):
    """Catálogo atual de uma fonte (um por fonte), gerado pela introspecção.

    Guardado para não refazer a introspecção a cada pergunta. Numa fonte CSV,
    os dados só mudam na importação, então o catálogo é regerado só ali.
    """

    __tablename__ = "source_catalogs"

    # A própria fonte é a chave: no máximo um catálogo por fonte
    source_id: Mapped[int] = mapped_column(
        ForeignKey("sources.id", ondelete="CASCADE"), primary_key=True
    )
    # Versão da importação que gerou este catálogo (None em banco externo)
    import_version: Mapped[int | None]
    generated_at: Mapped[datetime] = mapped_column(server_default=func.now())
    # ask_to_data.catalog.models.Catalog serializado (model_dump(mode="json"))
    catalog: Mapped[dict[str, Any]]


class QuestionLog(Base):
    """Uma pergunta feita ao grafo e o que aconteceu com ela.

    Serve ao histórico na interface, à avaliação (que SQL o modelo gerou, em
    quantas tentativas) e à auditoria (consultas bloqueadas por segurança).
    Não guarda as linhas do resultado: só a contagem. Os dados continuam
    só na fonte.
    """

    __tablename__ = "question_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    # SET NULL, não CASCADE: apagar a fonte não apaga o histórico, para a
    # auditoria de consultas bloqueadas sobreviver. O nome fica guardado à parte.
    source_id: Mapped[int | None] = mapped_column(
        ForeignKey("sources.id", ondelete="SET NULL"), index=True
    )
    source_name: Mapped[str | None]
    question: Mapped[str]
    generated_sql: Mapped[str | None]
    validated_sql: Mapped[str | None]
    explanation: Mapped[str | None]
    attempts: Mapped[int]
    # None = respondida sem erro
    error_kind: Mapped[ErrorKind | None] = mapped_column(
        Enum(
            ErrorKind,
            native_enum=False,
            create_constraint=True,
            length=20,
            values_callable=lambda kinds: [k.value for k in kinds],
        )
    )
    error_message: Mapped[str | None]
    row_count: Mapped[int | None]
    truncated: Mapped[bool | None]
    answer: Mapped[str | None]
    # Modelo usado: para comparar taxas de acerto entre modelos na avaliação
    llm_model: Mapped[str]
    duration_ms: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)
