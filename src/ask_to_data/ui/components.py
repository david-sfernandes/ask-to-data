"""Peças de tela reaproveitadas pelas páginas."""

import base64
from functools import cache
from html import escape
from pathlib import Path
from typing import Literal

import pandas as pd
import streamlit as st

from ask_to_data.errors import ErrorKind
from ask_to_data.graph.run import Answer
from ask_to_data.graph.types import ChartSpec
from ask_to_data.query.executor import QueryResult

type BadgeColor = Literal["red", "orange", "yellow", "blue", "green", "violet", "gray"]

# Rótulo, ícone e cor de cada desfecho (resposta e histórico usam os mesmos)
STATUS: dict[ErrorKind | None, tuple[str, str, BadgeColor]] = {
    None: ("Respondida", ":material/check_circle:", "green"),
    ErrorKind.INVALID: ("Consulta inválida", ":material/error:", "orange"),
    ErrorKind.SECURITY: ("Bloqueada por segurança", ":material/shield:", "red"),
    ErrorKind.TIMEOUT: ("Tempo esgotado", ":material/timer_off:", "orange"),
    ErrorKind.INFRASTRUCTURE: (
        "Falha de infraestrutura",
        ":material/cloud_off:",
        "red",
    ),
}


def status_badge(kind: ErrorKind | None) -> None:
    label, icon, color = STATUS[kind]
    st.badge(label, icon=icon, color=color)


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


def render_answer(answer: Answer, *, key: str) -> None:
    """Corpo da resposta (dentro do balão do assistente). `key` diferencia os
    widgets quando várias respostas estão na tela."""
    state = answer.state
    result = state.result

    with st.container(horizontal=True, gap="small"):
        status_badge(state.error.kind if state.error else None)
        if result is not None:
            rows = f"{len(result.rows)}{'+' if result.truncated else ''} linhas"
            st.badge(rows, icon=":material/table_rows:", color="gray")
        attempts = f"{state.attempts} tentativa{'s' if state.attempts != 1 else ''}"
        st.badge(attempts, icon=":material/replay:", color="gray")
        st.badge(
            f"{answer.duration_ms / 1000:.1f} s",
            icon=":material/schedule:",
            color="gray",
        )

    if state.error:
        box = st.error if state.error.kind == ErrorKind.SECURITY else st.warning
        box(state.answer or state.error.message)
    else:
        st.markdown(state.answer or "Consulta executada.")

    frame = result_frame(result) if result else None
    charts = state.charts if frame is not None else []
    names = (["Gráficos"] if charts else []) + ["Tabela", "SQL"]
    tabs = dict(zip(names, st.tabs(names), strict=True))

    if charts and frame is not None:
        with tabs["Gráficos"]:
            for spec in charts:
                render_chart(spec, frame)

    with tabs["Tabela"]:
        if result is None or frame is None:
            st.caption("A consulta não chegou a rodar.")
        else:
            if result.truncated:
                st.caption(
                    f":material/warning: Resultado cortado nas primeiras "
                    f"{len(result.rows)} linhas. Refine a pergunta para um recorte menor."
                )
            st.dataframe(frame, hide_index=True, height=min(38 + 35 * len(frame), 400))
            st.download_button(
                "Baixar CSV",
                frame.to_csv(index=False).encode(),
                file_name="resultado.csv",
                mime="text/csv",
                icon=":material/download:",
                key=f"download_{key}",
            )

    with tabs["SQL"]:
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
        st.markdown(f":material/lightbulb: _{explanation}_")
    if validated_sql:
        st.code(validated_sql, language="sql")
    elif generated_sql:
        # Sem SQL validado: mostrar o que o modelo propôs ajuda a entender o erro
        st.caption("SQL gerado pelo modelo (não executado)")
        st.code(generated_sql, language="sql")
    else:
        st.caption("Nenhum SQL foi gerado.")
    if error_message:
        st.caption(f"Detalhe técnico: {error_message}")


def render_chart(spec: ChartSpec, frame: pd.DataFrame) -> None:
    with st.container(border=True):
        st.markdown(f"**{spec.title}**")
        match spec.type:
            case "bar":
                st.bar_chart(frame, x=spec.x, y=spec.y, color=spec.color)
            case "line":
                st.line_chart(frame, x=spec.x, y=spec.y, color=spec.color)
            case "scatter":
                st.scatter_chart(frame, x=spec.x, y=spec.y, color=spec.color)


# --- chip do modelo -----------------------------------------------------------

ASSETS = Path(__file__).parent / "assets"

# Degradê do Gemini, aplicado dentro do próprio SVG
_GEMINI_FILL = (
    '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0" stop-color="#4796E3"/><stop offset=".55" stop-color="#9177C7"/>'
    '<stop offset="1" stop-color="#CA6673"/></linearGradient></defs>'
)

# Provedor → (nome na tela, arquivo do ícone, cor do ícone). Ícones do Simple
# Icons (CC0), embutidos na página: nada é baixado de fora ao abrir.
PROVIDERS: dict[str, tuple[str, str | None, str]] = {
    "openai": ("OpenAI", "openai.svg", "#FFFFFF"),
    "google": ("Gemini", "gemini.svg", "url(#g)"),
    "offline": ("Offline", None, ""),
}

_CHIP_CSS = """
<style>
.model-chip {
    display: inline-flex; align-items: center; gap: .45rem;
    padding: .2rem .75rem .2rem .3rem; margin-top: .15rem;
    border: 1px solid #E2E4EE; border-radius: 999px; background: #FFFFFF;
    font-size: .8rem; color: #1E2235; line-height: 1.4;
    box-shadow: 0 1px 2px rgb(30 34 53 / .06);
}
.model-chip__icon {
    display: inline-flex; align-items: center; justify-content: center;
    width: 1.4rem; height: 1.4rem; border-radius: 999px; flex: none;
}
.model-chip__icon img { width: .85rem; height: .85rem; display: block; }
.model-chip__icon--openai { background: #111111; }
.model-chip__icon--google { background: #EEF2FD; }
.model-chip__icon--offline { background: #F3F4FA; color: #64748B; font-size: .8rem; }
.model-chip__provider { font-weight: 600; }
.model-chip__model { color: #64748B; font-family: ui-monospace, monospace; }
</style>
"""


@cache
def _icon_data_uri(file: str, fill: str) -> str:
    """SVG como data URI para um <img>. O st.html remove <svg> embutido (é
    sanitizado), mas aceita imagens; a cor vai dentro do próprio SVG, porque o
    CSS da página não alcança o conteúdo de um <img>."""
    svg = (ASSETS / file).read_text()
    extra = _GEMINI_FILL if fill.startswith("url(") else ""
    svg = svg.replace("<path ", f'{extra}<path fill="{fill}" ', 1)
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


def model_chip(provider: str, model: str) -> None:
    """Selo com o ícone do provedor e o nome do modelo (ex.: abaixo do chat)."""
    label, icon_file, fill = PROVIDERS.get(provider, (provider, None, ""))
    if icon_file:
        icon = f'<img src="{_icon_data_uri(icon_file, fill)}" alt="">'
    else:
        icon = "⦸"  # offline: sem marca
    model_text = (
        ""
        if provider == "offline"
        else f'<span class="model-chip__model">{escape(model)}</span>'
    )
    st.html(
        f"{_CHIP_CSS}"
        '<div class="model-chip" title="Definido em LLM_PROVIDER e LLM_MODEL no .env">'
        f'<span class="model-chip__icon model-chip__icon--{escape(provider)}">{icon}</span>'
        f'<span class="model-chip__provider">{escape(label)}</span>{model_text}</div>'
    )
