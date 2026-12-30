"""Histórico de perguntas (app.question_logs)."""

import pandas as pd
import streamlit as st
from sqlalchemy.orm import Session

from ask_to_data.db.engine import get_app_engine
from ask_to_data.history.store import recent_questions
from ask_to_data.ui.components import STATUS, render_sql, status_badge

st.title("Histórico")
st.caption("Todas as perguntas feitas, com o SQL e o desfecho de cada uma.")

source_id: int | None = st.session_state.get("source_id")
with st.container(horizontal=True, vertical_alignment="bottom"):
    only_active = st.toggle(
        "Só da fonte selecionada",
        value=source_id is not None,
        disabled=source_id is None,
    )
    limit = st.segmented_control(
        "Últimas", [20, 50, 100, 200], default=20, required=True
    )

with Session(get_app_engine()) as session:
    logs = recent_questions(
        session, source_id=source_id if only_active else None, limit=limit or 20
    )

if not logs:
    st.info("Nenhuma pergunta registrada ainda.", icon=":material/history:")
    st.stop()

answered = sum(log.error_kind is None for log in logs)
blocked = sum(log.error_kind is not None for log in logs)
average = sum(log.duration_ms for log in logs) / len(logs) / 1000
with st.container(horizontal=True):
    st.metric("Perguntas", len(logs), border=True)
    st.metric("Respondidas", f"{answered / len(logs):.0%}", border=True)
    st.metric("Com erro", blocked, border=True)
    st.metric("Tempo médio", f"{average:.1f} s", border=True)

frame = pd.DataFrame(
    [
        {
            "quando": log.created_at,
            "fonte": log.source_name or "—",
            "pergunta": log.question,
            "status": STATUS[log.error_kind][0],
            "linhas": log.row_count,
            "tempo (s)": log.duration_ms / 1000,
        }
        for log in logs
    ]
)

st.caption("Clique numa linha para ver os detalhes.")
event = st.dataframe(
    frame,
    hide_index=True,
    on_select="rerun",
    selection_mode="single-row",
    column_config={
        "quando": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm"),
        "pergunta": st.column_config.TextColumn(width="large"),
        "tempo (s)": st.column_config.NumberColumn(format="%.1f"),
    },
)

if selected := event.get("selection", {}).get("rows"):
    log = logs[selected[0]]
    with st.container(border=True):
        st.markdown(f"#### {log.question}")
        with st.container(horizontal=True, gap="small"):
            status_badge(log.error_kind)
            st.badge(log.source_name or "fonte excluída", icon=":material/database:")
            st.badge(log.llm_model, icon=":material/auto_awesome:", color="violet")
            st.badge(
                f"{log.duration_ms / 1000:.1f} s",
                icon=":material/schedule:",
                color="gray",
            )
        if log.answer:
            if log.error_kind:
                st.warning(log.answer)
            else:
                st.markdown(log.answer)
        if log.truncated:
            st.caption("O resultado tinha mais linhas que o limite e foi cortado.")
        render_sql(
            validated_sql=log.validated_sql,
            generated_sql=log.generated_sql,
            explanation=log.explanation,
            error_message=log.error_message,
        )
