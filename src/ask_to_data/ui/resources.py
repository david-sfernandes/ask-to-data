"""Objetos criados uma vez por processo do Streamlit (st.cache_resource).

O script roda de novo a cada clique; sem o cache, cada clique abriria um pool
de conexões e montaria o grafo do zero.
"""

from pathlib import Path

import streamlit as st
from langgraph.graph.state import CompiledStateGraph

from ask_to_data.config import get_settings
from ask_to_data.db.engine import get_app_engine
from ask_to_data.graph.build import build_graph
from ask_to_data.graph.llm import create_llm
from ask_to_data.log import configure_logging
from ask_to_data.sources.service import SourceService

PROJECT_ROOT = Path(__file__).resolve().parents[3]


@st.cache_resource
def get_service() -> SourceService:
    configure_logging(PROJECT_ROOT / "logs")
    return SourceService(get_app_engine(), get_settings())


@st.cache_resource
def get_graph() -> CompiledStateGraph:
    """Levanta ValueError se o LLM não estiver configurado (falta a chave).

    O cache_resource não guarda exceções: depois de corrigir o .env e
    reiniciar, a próxima chamada tenta de novo.
    """
    settings = get_settings()
    return build_graph(get_service(), create_llm(settings), settings)
