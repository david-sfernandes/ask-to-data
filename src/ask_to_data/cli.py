"""Ponto de entrada da aplicação: `uv run ask-to-data [comando]`.

    ask-to-data                  prepara o banco e inicia a aplicação (= run)
    ask-to-data setup            só prepara o banco (confere a conexão, aplica migrações)
    ask-to-data import PASTA     importa uma pasta de CSVs como fonte
    ask-to-data connect ...      cadastra um Postgres externo como fonte (pede a senha)
    ask-to-data gerar-chave      gera a SOURCES_SECRET_KEY (senhas de bancos externos)
    ask-to-data catalog ID       mostra o catálogo de uma fonte, como vai no prompt
    ask-to-data sources          lista as fontes cadastradas (e seus ids)
    ask-to-data ask ID "PERGUNTA"  responde a uma pergunta sobre a fonte (usa o LLM)

O setup é idempotente: rodar de novo com tudo em dia não muda nada. Por isso o
`run` o executa sempre antes de subir a interface.
"""

import argparse
import getpass
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from alembic import command
from alembic.config import Config
from pydantic import SecretStr, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from ask_to_data.catalog.render import render_catalog
from ask_to_data.config import Settings, get_settings
from ask_to_data.db.engine import get_app_engine
from ask_to_data.errors import SourceError
from ask_to_data.graph.build import build_graph
from ask_to_data.graph.llm import create_llm
from ask_to_data.graph.run import answer_question
from ask_to_data.log import configure_logging
from ask_to_data.sources.csv.types import CSVFile
from ask_to_data.sources.secrets import generate_key
from ask_to_data.sources.service import SourceService
from ask_to_data.sources.types import CSVSourceRequest, PostgresSourceRequest

# src/ask_to_data/cli.py → raiz do projeto, onde ficam alembic.ini e migrations/.
# Funciona com o pacote instalado em modo editável (o padrão do uv) ou rodando
# de dentro do repositório; uma imagem Docker precisa copiar os dois junto.
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class SetupError(Exception):
    """Algo impede a aplicação de subir; a mensagem diz como resolver."""


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    configure_logging(PROJECT_ROOT / "logs")
    try:
        return args.handler(args)
    except SetupError as error:
        print(f"Erro: {error}", file=sys.stderr)
        return 1


def start() -> int:
    """`uv run start`: prepara o banco e abre a interface (o mesmo que `run`)."""
    return main(["run"])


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

    connect_parser = commands.add_parser(
        "connect", help="cadastra um Postgres externo como fonte (pede a senha)"
    )
    connect_parser.add_argument("--nome", required=True, help="nome da fonte")
    connect_parser.add_argument("--host", required=True)
    connect_parser.add_argument("--porta", type=int, default=5432)
    connect_parser.add_argument("--banco", required=True, help="nome do banco")
    connect_parser.add_argument("--usuario", required=True)
    connect_parser.add_argument(
        "--schema", default="public", help="schema consultado (padrão: public)"
    )
    connect_parser.add_argument(
        "--ssl",
        default="prefer",
        choices=["disable", "allow", "prefer", "require", "verify-ca", "verify-full"],
        help="modo SSL do libpq (padrão: prefer)",
    )
    connect_parser.add_argument(
        "--com-valores",
        action="store_true",
        help="mandar valores de exemplo das colunas ao LLM (padrão: não)",
    )
    connect_parser.set_defaults(handler=_connect)

    commands.add_parser(
        "gerar-chave", help="gera uma SOURCES_SECRET_KEY para o .env"
    ).set_defaults(handler=_generate_key)

    catalog_parser = commands.add_parser(
        "catalog", help="mostra o catálogo de uma fonte"
    )
    catalog_parser.add_argument("fonte", type=int, help="id da fonte")
    catalog_parser.add_argument(
        "--atualizar", action="store_true", help="lê de novo a estrutura no banco"
    )
    catalog_parser.set_defaults(handler=_catalog)

    commands.add_parser("sources", help="lista as fontes cadastradas").set_defaults(
        handler=_sources
    )

    ask_parser = commands.add_parser(
        "ask", help="responde a uma pergunta sobre uma fonte (usa o LLM)"
    )
    ask_parser.add_argument("fonte", type=int, help="id da fonte (veja: sources)")
    ask_parser.add_argument("pergunta", help="a pergunta, entre aspas")
    ask_parser.add_argument(
        "--linhas", type=int, default=20, help="linhas do resultado a mostrar (20)"
    )
    ask_parser.set_defaults(handler=_ask)
    return parser


# --- comandos ----------------------------------------------------------------


def _run(_args: argparse.Namespace) -> int:
    _setup(_args)
    settings = _load_settings()
    app = PROJECT_ROOT / "src" / "ask_to_data" / "ui" / "app.py"
    # sys.executable -m streamlit: usa o Streamlit do mesmo venv do CLI.
    # cwd na raiz: é de lá que o Streamlit lê .streamlit/config.toml e o .env.
    # O limite de upload do Streamlit acompanha o da fonte (padrão dele: 200 MB).
    command_line = [
        sys.executable, "-m", "streamlit", "run", str(app),
        "--server.maxUploadSize", str(settings.max_source_size_mb),
    ]  # fmt: skip
    try:
        return subprocess.run(command_line, cwd=PROJECT_ROOT, check=False).returncode
    except KeyboardInterrupt:  # Ctrl+C encerra o Streamlit e volta ao terminal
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


def _connect(args: argparse.Namespace) -> int:
    _setup(args)
    settings = get_settings()
    # getpass: a senha não aparece na tela nem fica no histórico do shell,
    # como ficaria se fosse um argumento
    password = getpass.getpass(f"Senha de {args.usuario}@{args.host}: ")
    try:
        request = PostgresSourceRequest(
            name=args.nome,
            host=args.host,
            port=args.porta,
            database=args.banco,
            user=args.usuario,
            password=SecretStr(password),
            schema_name=args.schema,
            sslmode=args.ssl,
            include_values=args.com_valores,
        )
        print("Conectando e lendo a estrutura...", flush=True)
        result = SourceService(get_app_engine(), settings).add_source(request)
    except ValidationError as error:
        raise SetupError(f"dados de conexão inválidos: {error}") from error
    except SourceError as error:
        raise SetupError(f"cadastro recusado: {error}") from error

    print(
        f"Fonte '{result.source_name}' (id {result.source_id}), schema "
        f"{result.schema}: {len(result.tables)} tabela(s)"
    )
    for table in result.tables:
        print(f"  {table}")
    if result.write_privileges:
        print(
            "\nAviso: esta credencial pode gravar no banco. As consultas continuam "
            "só de leitura (validador + transação READ ONLY), mas o ideal é um "
            "usuário só de leitura."
        )
    print(f"Detalhes: ask-to-data catalog {result.source_id}")
    return 0


def _generate_key(_args: argparse.Namespace) -> int:
    print("Coloque no .env (e guarde: trocar a chave invalida as senhas salvas):\n")
    print(f"SOURCES_SECRET_KEY={generate_key()}")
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
        f"Catálogo {values}, gerado em {catalog.generated_at:%d/%m/%Y %H:%M} (UTC)."
        " Este é o texto que vai para o prompt:\n"
    )
    # Exatamente o que o LLM recebe: conferir aqui é conferir o prompt
    print(render_catalog(catalog), end="")
    return 0


def _sources(_args: argparse.Namespace) -> int:
    settings = _load_settings()
    _check_database(settings)
    sources = SourceService(get_app_engine(), settings).list_sources()
    if not sources:
        print("Nenhuma fonte cadastrada. Importe uma: ask-to-data import PASTA")
        return 0
    print(f"{'id':>4}  {'nome':30} {'tipo':10} atualizada em")
    for source in sources:
        print(
            f"{source.id:>4}  {source.name:30} {source.kind:10} "
            f"{source.updated_at:%d/%m/%Y %H:%M}"
        )
    return 0


def _ask(args: argparse.Namespace) -> int:
    settings = _load_settings()
    _check_database(settings)
    try:
        llm = create_llm(settings)
    except ValueError as error:  # falta chave ou LLM_MODEL no .env
        raise SetupError(str(error)) from error

    engine = get_app_engine()
    graph = build_graph(SourceService(engine, settings), llm, settings)
    print("Pensando...", flush=True)
    answer = answer_question(
        graph,
        engine,
        question=args.pergunta,
        source_id=args.fonte,
        llm_model=settings.model_label,
    )
    state = answer.state

    print(f"\n{state.answer}\n")
    if state.explanation:
        print(f"Consulta: {state.explanation}")
    sql = state.validated_sql or state.generated_sql
    if sql:
        print(f"\n{sql}\n")
    if state.result is not None:
        _print_table(state.result.columns, state.result.rows, args.linhas)
        if state.result.truncated:
            print("(resultado cortado no limite de linhas)")
    for chart in state.charts:
        color = f", cor={chart.color}" if chart.color else ""
        print(f"Gráfico {chart.type}: {chart.title} (x={chart.x}, y={chart.y}{color})")
    if state.error is not None:
        print(f"Erro ({state.error.kind}): {state.error.message}")

    log = f", log #{answer.log_id}" if answer.log_id else ""
    print(
        f"\n{state.attempts} tentativa(s), {answer.duration_ms / 1000:.1f}s, "
        f"{settings.model_label}{log}"
    )
    return 0 if state.error is None else 1


def _print_table(
    columns: list[str], rows: list[tuple[object, ...]], limit: int
) -> None:
    shown = [[_cell(value) for value in row] for row in rows[:limit]]
    widths = [
        max(len(column), *(len(row[i]) for row in shown)) if shown else len(column)
        for i, column in enumerate(columns)
    ]
    print("  ".join(c.ljust(w) for c, w in zip(columns, widths, strict=True)))
    print("  ".join("-" * w for w in widths))
    for row in shown:
        print("  ".join(v.ljust(w) for v, w in zip(row, widths, strict=True)))
    if len(rows) > limit:
        print(f"... mais {len(rows) - limit} linha(s)")
    print()


def _cell(value: object, max_width: int = 40) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= max_width else text[: max_width - 1] + "…"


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
    config = Config(str(ini))
    # O logging já foi configurado pelo main(); o env.py não deve trocá-lo
    config.attributes["configure_logger"] = False
    return config
