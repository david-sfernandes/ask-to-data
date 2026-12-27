"""Importa uma pasta de CSVs como uma fonte de dados.

Uso:
    uv run alembic upgrade head          # uma vez, para criar as tabelas de app
    uv run python scripts/import_csv.py data/anatel
    uv run python scripts/import_csv.py data/anatel --nome telecom

Cada arquivo .csv da pasta vira uma tabela no schema src_<nome>. Sem --nome,
o nome da fonte é o nome da pasta. Reimportar com o mesmo nome substitui tudo.
"""

import argparse
import sys
import time
from pathlib import Path

from ask_to_data.config import get_settings
from ask_to_data.db.engine import get_app_engine
from ask_to_data.sources.csv.importer import CSVFile, CSVImportError, import_csv_source


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("pasta", type=Path, help="pasta com os arquivos .csv")
    parser.add_argument("--nome", help="nome da fonte (padrão: nome da pasta)")
    args = parser.parse_args()

    folder: Path = args.pasta
    paths = sorted(p for p in folder.iterdir() if p.suffix.lower() == ".csv")
    if not paths:
        print(f"Nenhum .csv em {folder}", file=sys.stderr)
        return 1

    settings = get_settings()
    # Conferir o tamanho antes de ler: não faz sentido carregar 1,5 GB na
    # memória só para recusar depois. O importador confere de novo.
    total = sum(p.stat().st_size for p in paths)
    if total > settings.max_source_bytes:
        print(
            f"A pasta tem {total / 1024**2:.1f} MB; o limite é "
            f"{settings.max_source_size_mb} MB (MAX_SOURCE_SIZE_MB no .env).",
            file=sys.stderr,
        )
        return 1

    files = [CSVFile(name=p.name, data=p.read_bytes()) for p in paths]
    start = time.perf_counter()
    try:
        result = import_csv_source(
            get_app_engine(),
            args.nome or folder.resolve().name,
            files,
            readonly_role=settings.readonly_db_user,
            max_bytes=settings.max_source_bytes,
        )
    except CSVImportError as error:
        print(f"Importação recusada: {error}", file=sys.stderr)
        return 1

    elapsed = time.perf_counter() - start
    print(
        f"Fonte '{result.source_name}' (schema {result.schema}), versão "
        f"{result.version}, {result.total_bytes / 1024**2:.1f} MB em {elapsed:.1f}s"
    )
    for table in result.tables:
        skipped = f", {table.skipped_rows} ignoradas" if table.skipped_rows else ""
        print(f"\n  {table.table} ({table.file}): {table.rows} linhas{skipped}")
        for column, column_type in table.column_types.items():
            print(f"    {column:30} {column_type}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
