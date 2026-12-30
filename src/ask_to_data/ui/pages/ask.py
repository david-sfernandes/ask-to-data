# pages/ask.py
import pandas as pd
import streamlit as st

from ask_to_data.config import get_settings
from ask_to_data.db.engine import get_app_engine
from ask_to_data.graph.run import answer_question
from ask_to_data.ui.resources import get_graph

st.title("Perguntar")
source_id = st.session_state.get("source_id")
if source_id is None:
    st.stop()  # interrompe a página aqui

with st.form("pergunta"):  # só roda ao clicar no botão,
    pergunta = st.text_input("Pergunta")  # não a cada tecla
    enviar = st.form_submit_button("Perguntar")

if enviar and pergunta:
    with st.spinner("Pensando..."):
        st.session_state.answer = answer_question(
            get_graph(),
            get_app_engine(),
            question=pergunta,
            source_id=source_id,
            llm_model=get_settings().llm_model,
        )

answer = st.session_state.get("answer")  # sobrevive aos próximos cliques
if answer:
    state = answer.state
    st.write(state.answer)
    if state.validated_sql:
        st.code(state.validated_sql, language="sql")
    if state.result:
        st.dataframe(pd.DataFrame(state.result.rows, columns=state.result.columns))
