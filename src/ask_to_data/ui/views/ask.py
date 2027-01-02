"""Página principal, em formato de conversa: pergunta em português, resposta
com SQL, tabela e gráficos.

Cada pergunta é independente (o modelo não vê as anteriores); a conversa na
tela é só o histórico desta sessão, por fonte.
"""

import streamlit as st

from ask_to_data.catalog.models import Catalog
from ask_to_data.config import get_settings
from ask_to_data.db.engine import get_app_engine
from ask_to_data.errors import SourceError
from ask_to_data.graph.run import Answer, answer_question
from ask_to_data.ui.components import model_chip, render_answer
from ask_to_data.ui.resources import get_graph, get_service

# Respostas mantidas na tela por fonte: cada uma redesenha tabela e gráficos.
# (Comentário, não docstring: o Streamlit escreve na página strings soltas.)
MAX_TURNS = 10
USER_AVATAR = ":material/person:"
ASSISTANT_AVATAR = ":material/query_stats:"

source_id: int | None = st.session_state.get("source_id")
if source_id is None:
    st.title("Pergunte aos Dados")
    with st.container(border=True):
        st.markdown(
            "#### :material/waving_hand: Bem-vindo\n"
            "Importe uma pasta de CSVs e pergunte em português: a resposta vem "
            "com o SQL usado, a tabela e gráficos."
        )
        st.page_link(
            "views/sources.py",
            label="Importar a primeira fonte",
            icon=":material/upload:",
        )
    st.stop()

try:
    graph = get_graph()
except ValueError as error:  # create_llm: falta chave ou LLM_MODEL no .env
    st.error(str(error), icon=":material/key_off:")
    st.caption(
        "Para testar sem API, use LLM_PROVIDER=offline no .env e reinicie a aplicação."
    )
    st.stop()

service = get_service()
source = service.get_source(source_id)
try:
    catalog: Catalog | None = service.get_catalog(source_id)
except SourceError:
    catalog = None

conversations: dict[int, list[Answer]] = st.session_state.setdefault(
    "conversations", {}
)
turns = conversations.setdefault(source_id, [])

with st.container(horizontal=True, vertical_alignment="center"):
    st.title(source.name, width="stretch")
    if turns and st.button("Nova conversa", icon=":material/add_comment:"):
        turns.clear()
        st.rerun()
if catalog:
    tables = ", ".join(f"`{t.name}`" for t in catalog.tables)
    st.caption(f":material/table: {len(catalog.tables)} tabela(s): {tables}")


def suggestions(catalog: Catalog | None) -> list[str]:
    """Perguntas de partida tiradas do catálogo (não dependem do LLM)."""
    if not catalog or not catalog.tables:
        return []
    table = max(catalog.tables, key=lambda t: t.estimated_rows or 0)
    texts = [f"Quantos registros há em {table.name}?"]
    categories = [
        c.name
        for c in table.columns
        if c.data_type in {"text", "character varying"}
        and c.stats
        and c.stats.common_values
    ]
    if categories:
        texts.append(f"Quais os 10 valores de {categories[0]} que mais aparecem?")
    texts.append(f"Mostre 10 linhas de {table.name}")
    return texts


# st.bottom: o rodapé fixo da página, com a caixa de pergunta e, logo abaixo,
# o modelo que vai responder. Lido aqui para a caixa de boas-vindas sumir já
# no rerun em que a pergunta chega.
settings = get_settings()
with st.bottom:
    typed = st.chat_input("Pergunte algo sobre os dados...")
    model_chip(settings.llm_provider, settings.model_label)
question = (typed or st.session_state.pop("pending_question", None) or "").strip()

if not turns and not question:
    with st.container(border=True):
        st.markdown("#### :material/forum: O que você quer saber?")
        st.caption(
            "Pergunte em português, citando o que quer ver e o período. "
            "Cada pergunta é respondida sozinha, sem lembrar das anteriores."
        )
        with st.container(horizontal=True, gap="small"):
            for index, text in enumerate(suggestions(catalog)):
                if st.button(text, key=f"suggestion_{index}", icon=":material/bolt:"):
                    st.session_state.pending_question = text
                    st.rerun()

for index, turn in enumerate(turns):
    with st.chat_message("user", avatar=USER_AVATAR):
        st.markdown(turn.state.question)
    with st.chat_message("assistant", avatar=ASSISTANT_AVATAR):
        render_answer(turn, key=f"{source_id}_{index}")

if question:
    with st.chat_message("user", avatar=USER_AVATAR):
        st.markdown(question)
    with st.chat_message("assistant", avatar=ASSISTANT_AVATAR):
        with st.spinner("Gerando e executando a consulta..."):
            answer = answer_question(
                graph,
                get_app_engine(),
                question=question,
                source_id=source_id,
                llm_model=settings.model_label,
            )
        turns.append(answer)
        del turns[:-MAX_TURNS]
        render_answer(answer, key=f"{source_id}_{len(turns) - 1}_new")
