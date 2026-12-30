import streamlit as st

from ask_to_data.ui.resources import get_service

sources = get_service().list_sources()
with st.sidebar:
    if sources:
        st.selectbox(
            "Fonte de dados",
            options=[s.id for s in sources],
            format_func=lambda sid: next(s.name for s in sources if s.id == sid),
            key="source_id",  # fica em st.session_state["source_id"]
        )
    else:
        st.info("Nenhuma fonte. Importe uma em Fontes.")

st.set_page_config(page_title="Pergunte aos Dados", layout="wide")

page = st.navigation(
    [
        st.Page("pages/ask.py", title="Perguntar", icon="💬", default=True),
        st.Page("pages/sources.py", title="Fontes", icon="🗂️"),
        st.Page("pages/history.py", title="Histórico", icon="🕘"),
    ]
)
page.run()
