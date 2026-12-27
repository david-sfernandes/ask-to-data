"""Importa um conjunto de CSVs como uma fonte de dados.

Uma fonte vira um schema src_<nome>, com uma tabela por arquivo
(docs/decisoes.md, decisões 4 a 7). Reimportar uma fonte com o mesmo nome
apaga o schema e cria de novo, numa única transação: quem consulta vê a versão
anterior ou a nova, nunca uma tabela pela metade.
"""

import io
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePath

from psycopg import Cursor, sql
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from ask_to_data.db.models import Source, SourceImport, SourceKind
from ask_to_data.sources.csv.parser import (
    MAX_IDENTIFIER_LENGTH,
    ColumnType,
    CSVParseError,
    ParsedCSV,
    normalize_identifier,
    parse_csv,
)

SCHEMA_PREFIX = "src_"
# Linhas por bloco enviado ao COPY: limita a memória do CSV intermediário
COPY_CHUNK_ROWS = 50_000


@dataclass(frozen=True)
class CSVFile:
    name: str
    """Nome original do arquivo, como 'reclamacoes.csv'. Vira o nome da tabela."""
    data: bytes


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


class CSVImportError(ValueError):
    """A importação foi recusada; nada foi gravado no banco."""


def schema_name_for(source_name: str) -> str:
    name = normalize_identifier(source_name)
    return SCHEMA_PREFIX + name[: MAX_IDENTIFIER_LENGTH - len(SCHEMA_PREFIX)]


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

    # Ler e inferir tipos antes de abrir a transação: é a parte lenta e a que
    # mais falha, e não precisa segurar conexão nem lock no banco
    parsed: dict[str, ParsedCSV] = {}
    for table, file in table_files.items():
        try:
            parsed[table] = parse_csv(file.data)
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

        # Mesma conexão e mesma transação do Session, mas com o cursor do
        # psycopg: o COPY e a composição segura de identificadores vêm dele
        raw = session.connection().connection.driver_connection
        with raw.cursor() as cursor:
            _recreate_schema(cursor, schema, readonly_role)
            for table, result in parsed.items():
                _create_table(cursor, schema, table, result)
                _copy_rows(cursor, schema, table, result)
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
                rows=len(result.df),
                skipped_rows=result.skipped_rows,
                column_types=result.column_types,
            )
            for table, result in parsed.items()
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
                        "encoding": parsed[t.table].encoding,
                        "delimiter": parsed[t.table].delimiter,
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
    total = sum(len(f.data) for f in files)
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


def _recreate_schema(cursor: Cursor, schema: str, readonly_role: str) -> None:
    schema_id = sql.Identifier(schema)
    # CASCADE apaga as tabelas junto. As permissões dadas ao schema antigo
    # somem com ele, por isso o GRANT é refeito a cada importação.
    cursor.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(schema_id))
    cursor.execute(sql.SQL("CREATE SCHEMA {}").format(schema_id))
    cursor.execute(
        sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
            schema_id, sql.Identifier(readonly_role)
        )
    )


def _create_table(cursor: Cursor, schema: str, table: str, parsed: ParsedCSV) -> None:
    table_id = sql.Identifier(schema, table)
    columns = sql.SQL(", ").join(
        # O tipo vem do enum ColumnType (valores fixos), nunca do arquivo
        sql.SQL("{} {}").format(sql.Identifier(column), sql.SQL(column_type.value))
        for column, column_type in parsed.column_types.items()
    )
    cursor.execute(sql.SQL("CREATE TABLE {} ({})").format(table_id, columns))

    # O cabeçalho original vai como comentário da coluna: o catálogo lê pelo
    # information_schema/pg_description e mostra "Mês" para a coluna mes
    for column, original in parsed.original_names.items():
        cursor.execute(
            sql.SQL("COMMENT ON COLUMN {} IS {}").format(
                sql.Identifier(schema, table, column), sql.Literal(original)
            )
        )


def _copy_rows(cursor: Cursor, schema: str, table: str, parsed: ParsedCSV) -> None:
    """Carrega o DataFrame com COPY, em formato CSV e em blocos.

    O pandas escreve o CSV em código vetorizado (rápido) e o Postgres converte
    cada valor para o tipo da coluna. Vazio sem aspas é NULL no COPY CSV; como
    o parser já transformou texto vazio em nulo, não há ambiguidade.
    """
    df = parsed.df
    if df.empty:
        return
    statement = sql.SQL("COPY {} ({}) FROM STDIN (FORMAT csv)").format(
        sql.Identifier(schema, table),
        sql.SQL(", ").join(sql.Identifier(c) for c in df.columns),
    )
    with cursor.copy(statement) as copy:
        for start in range(0, len(df), COPY_CHUNK_ROWS):
            buffer = io.StringIO()
            df.iloc[start : start + COPY_CHUNK_ROWS].to_csv(
                buffer, header=False, index=False
            )
            copy.write(buffer.getvalue())
