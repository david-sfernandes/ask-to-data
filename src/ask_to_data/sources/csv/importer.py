"""Importa um conjunto de CSVs como uma fonte de dados.

Uma fonte vira um schema src_<nome>, com uma tabela por arquivo
(docs/decisoes.md, decisões 4 a 7). Reimportar uma fonte com o mesmo nome
apaga o schema e cria de novo, numa única transação: quem consulta vê a versão
anterior ou a nova, nunca uma tabela pela metade.

Cada arquivo é lido duas vezes, em blocos (ver parser.py): a primeira passada,
fora da transação, decide os tipos; a segunda converte e envia ao COPY.
"""

import io
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePath
from typing import BinaryIO

from psycopg import Cursor, sql
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from ask_to_data.db.models import Source, SourceImport, SourceKind
from ask_to_data.db.session import psycopg_cursor
from ask_to_data.sources.csv.parser import (
    ColumnType,
    CSVLayout,
    CSVParseError,
    inspect_csv,
    iter_chunks,
    normalize_identifier,
)
from ask_to_data.sources.csv.schema import (
    create_source_schema,
    drop_source_schema,
    schema_name_for,
)
from ask_to_data.sources.errors import CSVImportError


@dataclass(frozen=True)
class CSVFile:
    name: str
    """Nome original do arquivo, como 'reclamacoes.csv'. Vira o nome da tabela."""
    file: BinaryIO
    """Conteúdo, com suporte a seek: é lido duas vezes. Não é fechado aqui."""

    @classmethod
    def from_bytes(cls, name: str, data: bytes) -> CSVFile:
        return cls(name, io.BytesIO(data))

    @property
    def size(self) -> int:
        size = self.file.seek(0, io.SEEK_END)
        self.file.seek(0)
        return size


@dataclass(frozen=True)
class ImportedTable:
    table: str
    file: str
    rows: int
    skipped_rows: int
    column_types: dict[str, ColumnType]


@dataclass(frozen=True)
class ImportResult:
    source_id: int
    source_name: str
    schema: str
    version: int
    total_bytes: int
    tables: list[ImportedTable]


def import_csv_source(
    engine: Engine,
    source_name: str,
    files: Sequence[CSVFile],
    *,
    readonly_role: str,
    max_bytes: int,
) -> ImportResult:
    """Cria ou substitui a fonte `source_name` com os arquivos dados.

    `readonly_role` recebe SELECT nas tabelas da fonte (e nada além disso).
    """
    if not any(char.isalnum() for char in source_name):
        raise CSVImportError("Informe um nome para a fonte.")
    name = normalize_identifier(source_name)
    schema = schema_name_for(source_name)

    total_bytes = _validate_files(files, max_bytes)
    table_files = _table_names(files)

    # Primeira passada antes de abrir a transação: é a que mais falha e não
    # precisa segurar conexão nem lock no banco
    layouts: dict[str, CSVLayout] = {}
    for table, file in table_files.items():
        try:
            layouts[table] = inspect_csv(file.file)
        except CSVParseError as error:
            raise CSVImportError(f"{file.name}: {error}") from error

    with Session(engine) as session, session.begin():
        # FOR UPDATE: duas importações simultâneas da mesma fonte ficam em fila
        source = session.scalar(
            select(Source).where(Source.name == name).with_for_update()
        )
        if source is None:
            source = Source(name=name, kind=SourceKind.CSV, schema_name=schema)
            session.add(source)
            session.flush()  # gera o id
        elif source.kind != SourceKind.CSV:
            raise CSVImportError(f"Já existe uma fonte '{name}' que não é de CSV.")

        last_version = session.scalar(
            select(func.max(SourceImport.version)).where(
                SourceImport.source_id == source.id
            )
        )
        version = (last_version or 0) + 1

        # Apagar e recriar na mesma transação: se algo falhar daqui em diante,
        # o schema antigo volta inteiro com o rollback
        drop_source_schema(session, schema)
        create_source_schema(session, schema, readonly_role)

        # Cursor do psycopg na mesma transação: o COPY e a composição segura
        # de identificadores vêm dele
        with psycopg_cursor(session) as cursor:
            for table, layout in layouts.items():
                _create_table(cursor, schema, table, layout)
                try:
                    _copy_rows(cursor, schema, table, table_files[table], layout)
                except CSVParseError as error:  # arquivo mudou entre as passadas
                    raise CSVImportError(
                        f"{table_files[table].name}: {error}"
                    ) from error
                # Estatísticas das colunas (valores frequentes, distintos,
                # nulos), usadas pelo planejador e pelo catálogo
                cursor.execute(
                    sql.SQL("ANALYZE {}").format(sql.Identifier(schema, table))
                )
            # As tabelas acabaram de ser criadas, então ON ALL TABLES basta;
            # não precisamos de ALTER DEFAULT PRIVILEGES (decisão 7)
            cursor.execute(
                sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(
                    sql.Identifier(schema), sql.Identifier(readonly_role)
                )
            )

        imported = [
            ImportedTable(
                table=table,
                file=table_files[table].name,
                rows=layout.rows,
                skipped_rows=layout.skipped_rows,
                column_types=layout.column_types,
            )
            for table, layout in layouts.items()
        ]
        session.add(
            SourceImport(
                source_id=source.id,
                version=version,
                total_bytes=total_bytes,
                tables=[
                    {
                        "file": t.file,
                        "table": t.table,
                        "rows": t.rows,
                        "skipped_rows": t.skipped_rows,
                        "encoding": layouts[t.table].encoding,
                        "delimiter": layouts[t.table].delimiter,
                    }
                    for t in imported
                ],
            )
        )
        source.updated_at = func.now()
        session.flush()
        source_id = source.id

    return ImportResult(
        source_id=source_id,
        source_name=name,
        schema=schema,
        version=version,
        total_bytes=total_bytes,
        tables=imported,
    )


def _validate_files(files: Sequence[CSVFile], max_bytes: int) -> int:
    if not files:
        raise CSVImportError("Nenhum arquivo enviado.")
    not_csv = [f.name for f in files if PurePath(f.name).suffix.lower() != ".csv"]
    if not_csv:
        raise CSVImportError(f"Só arquivos .csv são aceitos: {', '.join(not_csv)}.")
    total = sum(f.size for f in files)
    if total > max_bytes:
        raise CSVImportError(
            f"A fonte tem {total / 1024**2:.1f} MB; o limite é "
            f"{max_bytes / 1024**2:.0f} MB (MAX_SOURCE_SIZE_MB)."
        )
    return total


def _table_names(files: Sequence[CSVFile]) -> dict[str, CSVFile]:
    """Nome da tabela (nome do arquivo normalizado, sem extensão) → arquivo."""
    tables: dict[str, CSVFile] = {}
    for file in files:
        table = normalize_identifier(PurePath(file.name).stem)
        if table in tables:
            raise CSVImportError(
                f"'{tables[table].name}' e '{file.name}' virariam a mesma "
                f"tabela '{table}'. Renomeie um deles."
            )
        tables[table] = file
    return tables


def _create_table(cursor: Cursor, schema: str, table: str, layout: CSVLayout) -> None:
    table_id = sql.Identifier(schema, table)
    columns = sql.SQL(", ").join(
        # O tipo vem do enum ColumnType (valores fixos), nunca do arquivo
        sql.SQL("{} {}").format(sql.Identifier(c.name), sql.SQL(c.type.value))
        for c in layout.columns
    )
    cursor.execute(sql.SQL("CREATE TABLE {} ({})").format(table_id, columns))

    # O cabeçalho original vai como comentário da coluna: o catálogo lê pelo
    # information_schema/pg_description e mostra "Mês" para a coluna mes
    for column in layout.columns:
        cursor.execute(
            sql.SQL("COMMENT ON COLUMN {} IS {}").format(
                sql.Identifier(schema, table, column.name), sql.Literal(column.original)
            )
        )


def _copy_rows(
    cursor: Cursor, schema: str, table: str, file: CSVFile, layout: CSVLayout
) -> None:
    """Segunda passada: cada bloco convertido vai direto para o COPY.

    O pandas escreve o bloco em CSV (código vetorizado, rápido) e o Postgres
    converte cada valor para o tipo da coluna. Vazio sem aspas é NULL no COPY
    CSV; como o parser já transformou texto vazio em nulo, não há ambiguidade.
    Só um bloco fica na memória por vez.
    """
    statement = sql.SQL("COPY {} ({}) FROM STDIN (FORMAT csv)").format(
        sql.Identifier(schema, table),
        sql.SQL(", ").join(sql.Identifier(c.name) for c in layout.columns),
    )
    with cursor.copy(statement) as copy:
        for chunk in iter_chunks(file.file, layout):
            copy.write(chunk.to_csv(header=False, index=False))
