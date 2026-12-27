"""Conexão do usuário da aplicação com o Postgres da aplicação."""

from functools import cache

from sqlalchemy import Engine, create_engine

from ask_to_data.config import get_settings


@cache
def get_app_engine() -> Engine:
    """Engine única por processo: ela mantém o pool de conexões.

    No Streamlit, chamar isto dentro de st.cache_resource (ou só reaproveitar,
    já que o @cache faz o mesmo papel dentro do processo).
    """
    return create_engine(get_settings().app_db_url, pool_pre_ping=True)
