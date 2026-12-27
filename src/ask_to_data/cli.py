"""Ponto de entrada da aplicação: `uv run ask-to-data [comando]`.

    ask-to-data                  prepara o banco e inicia a aplicação (= run)
    ask-to-data setup            só prepara o banco (confere a conexão, aplica migrações)
    ask-to-data import PASTA     importa uma pasta de CSVs como fonte
    ask-to-data catalog ID       mostra o catálogo de uma fonte (o que o LLM vai ver)

O setup é idempotente: rodar de novo com tudo em dia não muda nada. Por isso o
`run` o executa sempre antes de subir a interface.
"""

import argparse
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from ask_to_data.config import Settings, get_settings
from ask_to_data.db.engine import get_app_engine
from ask_to_data.sources.csv.types import CSVFile
from ask_to_data.sources.errors import SourceError
from ask_to_data.sources.service import SourceService
from ask_to_data.sources.types import CSVSourceRequest

# src/ask_to_data/cli.py → raiz do projeto, onde ficam alembic.ini e migrations/.
# Funciona com o pacote instalado em modo editável (o padrão do uv) ou rodando
# de dentro do repositório; uma imagem Docker precisa copiar os dois junto.
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class SetupError(Exception):
    """Algo impede a aplicação de subir; a mensagem diz como resolver."""


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return args.handler(args)
    except SetupError as error:
        print(f"Erro: {error}", file=sys.stderr)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ask-to-data", description=(__doc__ or "").split("\n")[0]
    )
    parser.set_defaults(handler=_run)
    commands = parser.add_subparsers(title="comandos")

    commands.add_parser(
        "run", help="prepara o banco e inicia a aplicação"
    ).set_defaults(handler=_run)
    commands.add_parser(
        "setup", help="confere a conexão e aplica as migrações"
    ).set_defaults(handler=_setup)

    import_parser = commands.add_parser("import", help="importa uma pasta de CSVs")
    import_parser.add_argument("pasta", type=Path, help="pasta com os arquivos .csv")
    import_parser.add_argument("--nome", help="nome da fonte (padrão: nome da pasta)")
    import_parser.add_argument(
        "--sem-valores",
        action="store_true",
        help="não mandar valores de exemplo das colunas ao LLM (dados sensíveis)",
    )
    import_parser.set_defaults(handler=_import)

    catalog_parser = commands.add_parser(
        "catalog", help="mostra o catálogo de uma fonte"
    )
    catalog_parser.add_argument("fonte", type=int, help="id da fonte")
    catalog_parser.add_argument(
        "--atualizar", action="store_true", help="lê de novo a estrutura no banco"
    )
    catalog_parser.set_defaults(handler=_catalog)
    return parser


# --- comandos ----------------------------------------------------------------


def _run(_args: argparse.Namespace) -> int:
    _setup(_args)
    # Etapa 4: aqui entra o Streamlit, algo como
    #   subprocess.run(["streamlit", "run", PROJECT_ROOT / "ui" / "app.py",
    #                   "--server.maxUploadSize", str(settings.max_source_size_mb)])
    print("Banco pronto. A interface ainda não existe (etapa 4 do plano).")
    return 0


def _setup(_args: argparse.Namespace) -> int:
    settings = _load_settings()
    _check_database(settings)
    print("Aplicando migrações...", flush=True)
    command.upgrade(_alembic_config(), "head")
    return 0


def _import(args: argparse.Namespace) -> int:
    _setup(args)  # garante as tabelas de app antes de importar
    settings = get_settings()

    folder: Path = args.pasta
    if not folder.is_dir():
        raise SetupError(f"{folder} não é uma pasta.")
    paths = sorted(p for p in folder.iterdir() if p.suffix.lower() == ".csv")
    if not paths:
        raise SetupError(f"Nenhum .csv em {folder}.")

    # Conferir o tamanho antes de abrir: o importador confere de novo, mas
    # assim a mensagem sai antes de qualquer leitura
    total = sum(p.stat().st_size for p in paths)
    if total > settings.max_source_bytes:
        raise SetupError(
            f"A pasta tem {total / 1024**2:.1f} MB; o limite é "
            f"{settings.max_source_size_mb} MB (MAX_SOURCE_SIZE_MB no .env)."
        )

    start = time.perf_counter()
    # Os arquivos ficam abertos (não carregados) até o fim: o importador lê
    # cada um duas vezes, em blocos
    with ExitStack() as stack:
        files = [CSVFile(p.name, stack.enter_context(p.open("rb"))) for p in paths]
        request = CSVSourceRequest(
            name=args.nome or folder.resolve().name,
            files=files,
            include_values=not args.sem_valores,
        )
        service = SourceService(get_app_engine(), settings)
        try:
            result = service.add_source(request)
        except SourceError as error:
            raise SetupError(f"importação recusada: {error}") from error

    elapsed = time.perf_counter() - start
    print(
        f"Fonte '{result.source_name}' (id {result.source_id}, schema "
        f"{result.schema}), versão {result.version}, "
        f"{result.total_bytes / 1024**2:.1f} MB em {elapsed:.1f}s"
    )
    for table in result.tables:
        skipped = f", {table.skipped_rows} ignoradas" if table.skipped_rows else ""
        print(f"\n  {table.table} ({table.file}): {table.rows} linhas{skipped}")
        for column, column_type in table.column_types.items():
            print(f"    {column:30} {column_type}")

    catalog = service.get_catalog(result.source_id)
    print(f"\nCatálogo gerado: {len(catalog.relations)} relação(ões) encontrada(s).")
    for relation in catalog.relations:
        print(f"  {relation.source} → {relation.target} ({relation.kind})")
    print(f"Detalhes: ask-to-data catalog {result.source_id}")
    return 0


def _catalog(args: argparse.Namespace) -> int:
    settings = _load_settings()
    _check_database(settings)
    service = SourceService(get_app_engine(), settings)
    try:
        if args.atualizar:
            catalog = service.refresh_catalog(args.fonte)
        else:
            catalog = service.get_catalog(args.fonte)
    except SourceError as error:
        raise SetupError(str(error)) from error

    values = "com valores de exemplo" if catalog.include_values else "sem valores"
    print(
        f"Schema {catalog.schema_name}, {values}, gerado em "
        f"{catalog.generated_at:%d/%m/%Y %H:%M} (UTC)"
    )
    for table in catalog.tables:
        rows = "?" if table.estimated_rows is None else f"~{table.estimated_rows}"
        print(f"\n  {table.name} ({rows} linhas)")
        for column in table.columns:
            stats = column.stats
            distinct = (
                f"{stats.estimated_distinct} distintos"
                if stats and stats.estimated_distinct is not None
                else ""
            )
            print(f"    {column.name:30} {column.data_type:28} {distinct}")
            if column.description and column.description != column.name:
                print(f"      original: {column.description}")
            if stats and stats.common_values:
                kind = "todos" if stats.common_values_complete else "frequentes"
                shown = ", ".join(stats.common_values[:10])
                more = "..." if len(stats.common_values) > 10 else ""
                print(f"      valores ({kind}): {shown}{more}")
    if catalog.relations:
        print("\n  Relações:")
        for relation in catalog.relations:
            print(f"    {relation.source} → {relation.target} ({relation.kind})")
    return 0


# --- passos do setup ---------------------------------------------------------


def _load_settings() -> Settings:
    try:
        return get_settings()
    except ValidationError as error:
        missing = ", ".join(str(e["loc"][0]).upper() for e in error.errors())
        raise SetupError(
            f"configuração incompleta ({missing}). Copie .env.example para .env "
            "e preencha os valores."
        ) from error


def _check_database(settings: Settings) -> None:
    try:
        with get_app_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError as error:
        raise SetupError(
            f"não foi possível conectar ao Postgres em "
            f"{settings.postgres_host}:{settings.postgres_port} como "
            f"{settings.app_db_user}. O container está rodando? "
            "Tente: docker compose up -d\n"
            f"Detalhe: {error.orig}"
        ) from error


def _alembic_config() -> Config:
    ini = PROJECT_ROOT / "alembic.ini"
    if not ini.exists():
        raise SetupError(f"{ini} não encontrado: rode a partir do repositório.")
    return Config(str(ini))
