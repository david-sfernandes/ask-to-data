"""Peças de tela reaproveitadas pelas páginas."""

import pandas as pd
import streamlit as st

from ask_to_data.errors import ErrorKind
from ask_to_data.graph.run import Answer
from ask_to_data.graph.types import ChartSpec
from ask_to_data.query.executor import QueryResult

ERROR_LABELS = {
    ErrorKind.INVALID: "Consulta inválida",
    ErrorKind.SECURITY: "Bloqueada por segurança",
    ErrorKind.TIMEOUT: "Tempo esgotado",
    ErrorKind.INFRASTRUCTURE: "Falha de infraestrutura",
}


def result_frame(result: QueryResult) -> pd.DataFrame:
    return pd.DataFrame(result.rows, columns=_unique(result.columns))


def _unique(columns: list[str]) -> list[str]:
    """Um JOIN pode trazer duas colunas "id"; o Streamlit recusa nomes repetidos."""
    seen: dict[str, int] = {}
    names = []
    for column in columns:
        count = seen.get(column, 0)
        seen[column] = count + 1
        names.append(column if count == 0 else f"{column}_{count + 1}")
    return names


def render_answer(answer: Answer) -> None:
    state = answer.state
    st.markdown(f"#### {state.question}")

    if state.error:
        label = ERROR_LABELS[state.error.kind]
        if state.error.kind == ErrorKind.SECURITY:
            st.error(f"**{label}.** {state.answer}")
        else:
            st.warning(f"**{label}.** {state.answer}")
    else:
        st.success(state.answer or "Consulta executada.")

    result = state.result
    cols = st.columns(3)
    cols[0].metric("Linhas", len(result.rows) if result else "—")
    cols[1].metric("Tentativas", state.attempts)
    cols[2].metric("Tempo", f"{answer.duration_ms / 1000:.1f} s")

    tab_charts, tab_table, tab_sql = st.tabs(["Gráficos", "Tabela", "SQL"])
    frame = result_frame(result) if result else None

    with tab_charts:
        if frame is not None and state.charts:
            for spec in state.charts:
                render_chart(spec, frame)
        else:
            st.caption("Sem gráficos para esta resposta.")

    with tab_table:
        if result is None or frame is None:
            st.caption("A consulta não chegou a rodar.")
        else:
            if result.truncated:
                st.warning(
                    f"Resultado cortado: mostrando só as primeiras {len(result.rows)} "
                    "linhas. Refine a pergunta para ver um recorte menor."
                )
            st.dataframe(frame, hide_index=True)
            st.download_button(
                "Baixar CSV",
                frame.to_csv(index=False).encode(),
                file_name="resultado.csv",
                mime="text/csv",
            )

    with tab_sql:
        render_sql(
            validated_sql=state.validated_sql,
            generated_sql=state.generated_sql,
            explanation=state.explanation,
            error_message=state.error.message if state.error else None,
        )


def render_sql(
    *,
    validated_sql: str | None,
    generated_sql: str | None,
    explanation: str | None,
    error_message: str | None,
) -> None:
    if explanation:
        st.markdown(f"_{explanation}_")
    if validated_sql:
        st.caption("Consulta executada (depois da validação)")
        st.code(validated_sql, language="sql")
    if generated_sql and generated_sql != validated_sql:
        st.caption("SQL gerado pelo modelo")
        st.code(generated_sql, language="sql")
    if not (validated_sql or generated_sql):
        st.caption("Nenhum SQL foi gerado.")
    if error_message:
        st.caption(f"Detalhe técnico: {error_message}")


def render_chart(spec: ChartSpec, frame: pd.DataFrame) -> None:
    st.markdown(f"**{spec.title}**")
    match spec.type:
        case "bar":
            st.bar_chart(frame, x=spec.x, y=spec.y, color=spec.color)
        case "line":
            st.line_chart(frame, x=spec.x, y=spec.y, color=spec.color)
        case "scatter":
            st.scatter_chart(frame, x=spec.x, y=spec.y, color=spec.color)
