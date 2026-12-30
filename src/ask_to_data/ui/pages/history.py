"""Histórico de perguntas (app.question_logs)."""

import pandas as pd
import streamlit as st
from sqlalchemy.orm import Session

from ask_to_data.db.engine import get_app_engine
from ask_to_data.history.store import recent_questions
from ask_to_data.ui.components import ERROR_LABELS, render_sql

st.title("Histórico")

source_id: int | None = st.session_state.get("source_id")
left, right = st.columns([3, 1])
only_active = left.toggle(
    "Só da fonte selecionada", value=source_id is not None, disabled=source_id is None
)
limit = right.selectbox("Quantas", [20, 50, 100, 200])

with Session(get_app_engine()) as session:
    logs = recent_questions(
        session, source_id=source_id if only_active else None, limit=limit
    )

if not logs:
    st.info("Nenhuma pergunta registrada ainda.")
    st.stop()

frame = pd.DataFrame(
    [
        {
            "quando": log.created_at,
            "fonte": log.source_name or "—",
            "pergunta": log.question,
            "status": ERROR_LABELS[log.error_kind] if log.error_kind else "OK",
            "linhas": log.row_count,
            "tentativas": log.attempts,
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
        "tempo (s)": st.column_config.NumberColumn(format="%.1f"),
    },
)

if selected := event.get("selection", {}).get("rows"):
    log = logs[selected[0]]
    st.divider()
    st.markdown(f"#### {log.question}")
    st.caption(
        f"{log.source_name or 'fonte excluída'} · modelo {log.llm_model} · "
        f"{log.attempts} tentativa(s) · {log.duration_ms / 1000:.1f} s"
    )
    if log.answer:
        if log.error_kind:
            st.warning(log.answer)
        else:
            st.success(log.answer)
    if log.truncated:
        st.caption("O resultado tinha mais linhas que o limite e foi cortado.")
    render_sql(
        validated_sql=log.validated_sql,
        generated_sql=log.generated_sql,
        explanation=log.explanation,
        error_message=log.error_message,
    )
