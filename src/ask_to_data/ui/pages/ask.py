"""Página principal: pergunta em português, resposta com SQL, tabela e gráficos."""

import streamlit as st

from ask_to_data.config import get_settings
from ask_to_data.db.engine import get_app_engine
from ask_to_data.graph.run import Answer, answer_question
from ask_to_data.ui.components import render_answer
from ask_to_data.ui.resources import get_graph

st.title("Perguntar")

source_id: int | None = st.session_state.get("source_id")
if source_id is None:
    st.info("Escolha uma fonte na barra lateral ou importe uma nova.")
    st.page_link("pages/sources.py", label="Ir para Fontes", icon="🗂️")
    st.stop()

try:
    graph = get_graph()
except ValueError as error:  # create_llm sem chave
    st.error(str(error))
    st.caption(
        "Para testar sem API, use LLM_PROVIDER=offline no .env e reinicie a aplicação."
    )
    st.stop()

# Última resposta de cada fonte: trocar de fonte e voltar não perde a resposta
answers: dict[int, Answer] = st.session_state.setdefault("answers", {})

# O form só dispara o rerun no botão, não a cada tecla digitada
with st.form("pergunta"):
    question = st.text_area(
        "Pergunta",
        placeholder="Ex.: Quais as 10 empresas com mais reclamações em 2024?",
        height=90,
    )
    submitted = st.form_submit_button("Perguntar", type="primary")

if submitted:
    if not question.strip():
        st.warning("Escreva uma pergunta.")
    else:
        with st.spinner("Gerando e executando a consulta..."):
            answers[source_id] = answer_question(
                graph,
                get_app_engine(),
                question=question.strip(),
                source_id=source_id,
                llm_model=get_settings().model_label,
            )

if answer := answers.get(source_id):
    render_answer(answer)
