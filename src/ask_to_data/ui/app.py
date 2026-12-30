"""Ponto de entrada do Streamlit: roda a cada interação, em qualquer página.

    uv run ask-to-data          (prepara o banco e abre a interface)
    uv run streamlit run src/ask_to_data/ui/app.py

O seletor de fonte fica aqui, e não numa página: assim ele aparece em todas e
o valor (st.session_state["source_id"]) vale para todas.
"""

import streamlit as st
from sqlalchemy.exc import OperationalError

from ask_to_data.config import get_settings
from ask_to_data.ui.resources import get_service

# Tem que ser o primeiro comando st do script
st.set_page_config(page_title="Pergunte aos Dados", page_icon="💬", layout="wide")

try:
    sources = get_service().list_sources()
except OperationalError:
    st.error(
        "Não consegui conectar ao Postgres. Confira se o banco está de pé "
        "(docker compose up -d) e rode `uv run ask-to-data setup`."
    )
    st.stop()

names = {s.id: s.name for s in sources}

# Uma página pode pedir para trocar a fonte (ex.: logo depois de importar).
# O pedido é aplicado aqui, antes do selectbox existir: depois de criado, o
# valor de um widget não pode mais ser alterado no mesmo rerun.
if (selected := st.session_state.pop("select_source", None)) in names:
    st.session_state.source_id = selected
# Fonte apagada: o valor antigo não está mais nas opções
if st.session_state.get("source_id") not in names:
    st.session_state.pop("source_id", None)

with st.sidebar:
    st.title("Pergunte aos Dados")
    if sources:
        st.selectbox(
            "Fonte de dados",
            options=list(names),
            format_func=names.__getitem__,
            key="source_id",
        )
    else:
        st.info("Nenhuma fonte ainda. Importe uma em **Fontes**.")

    settings = get_settings()
    if settings.llm_provider == "offline":
        st.caption("Modelo: **offline** (respostas falsas, sem API)")
    else:
        st.caption(f"Modelo: {settings.llm_model}")

page = st.navigation(
    [
        st.Page("pages/ask.py", title="Perguntar", icon="💬", default=True),
        st.Page("pages/sources.py", title="Fontes", icon="🗂️"),
        st.Page("pages/history.py", title="Histórico", icon="🕘"),
    ]
)
page.run()
