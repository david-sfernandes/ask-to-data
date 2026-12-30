from pathlib import Path

import streamlit as st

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
def get_graph():
    settings = get_settings()
    return build_graph(get_service(), create_llm(settings), settings)