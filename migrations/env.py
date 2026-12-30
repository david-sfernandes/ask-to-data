"""Ambiente do Alembic: só gerencia o schema app.

Os schemas src_* (dados importados) são criados e apagados pelo importador
em tempo de execução e ficam fora das migrações.
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from ask_to_data.config import get_settings
from ask_to_data.db.models import APP_SCHEMA, Base

config = context.config
# Rodando `alembic` direto no terminal, o logging vem do alembic.ini. Chamado
# pelo nosso CLI, não: fileConfig substituiria a configuração da aplicação
# (src/ask_to_data/log.py) e desligaria os loggers já criados.
if config.config_file_name is not None and config.attributes.get(
    "configure_logger", True
):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

CONFIGURE_OPTIONS = {
    "target_metadata": target_metadata,
    # A tabela alembic_version também fica em app: o usuário da aplicação não
    # pode criar nada em public (o 01_roles.sh revoga esse acesso)
    "version_table_schema": APP_SCHEMA,
    # Comparar só o schema app no --autogenerate. Sem este filtro, o Alembic
    # veria as tabelas dos schemas src_* e proporia apagá-las.
    "include_schemas": True,
    "include_name": lambda name, type_, _parent: (
        type_ != "schema" or name == APP_SCHEMA
    ),
    "compare_type": True,
}


def run_migrations_offline() -> None:
    """Gera o SQL sem conectar (uv run alembic upgrade head --sql)."""
    context.configure(
        url=get_settings().app_db_url,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        **CONFIGURE_OPTIONS,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(get_settings().app_db_url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, **CONFIGURE_OPTIONS)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
