"""Fontes de dados: importar CSVs, ver o catálogo, atualizar e excluir."""

import pandas as pd
import streamlit as st

from ask_to_data.catalog.models import Catalog
from ask_to_data.catalog.render import render_catalog
from ask_to_data.config import get_settings
from ask_to_data.db.models import Source
from ask_to_data.errors import SourceError
from ask_to_data.sources.csv.types import CSVFile
from ask_to_data.sources.types import CSVSourceRequest
from ask_to_data.ui.resources import get_service

service = get_service()
settings = get_settings()

st.title("Fontes")
st.caption("Cada fonte é uma pasta de CSVs; cada arquivo vira uma tabela.")

# Mensagem que precisa sobreviver ao st.rerun() (senão some na hora)
if flash := st.session_state.pop("sources_flash", None):
    st.toast(flash, icon=":material/check_circle:")


def _number(value: int) -> str:
    return f"{value:,}".replace(",", ".")


@st.dialog("Excluir fonte")
def confirm_delete(source: Source) -> None:
    st.write(
        f"Excluir **{source.name}**? As tabelas importadas são apagadas; o "
        "histórico de perguntas fica, sem o vínculo com a fonte."
    )
    with st.container(horizontal=True):
        if st.button("Excluir", type="primary", icon=":material/delete:"):
            try:
                service.delete_source(source.id)
            except SourceError as error:
                st.error(str(error))
                return
            st.session_state.sources_flash = f"Fonte '{source.name}' excluída."
            st.rerun()
        if st.button("Cancelar"):
            st.rerun()


def import_form() -> None:
    with st.form("importar", clear_on_submit=True, border=False):
        name = st.text_input(
            "Nome da fonte",
            placeholder="ex.: reclamacoes_2024",
            help="Vira o nome do schema. Importar com um nome que já existe "
            "substitui os dados dessa fonte.",
        )
        files = st.file_uploader("Arquivos CSV", type="csv", accept_multiple_files=True)
        include_values = st.toggle(
            "Enviar valores de exemplo das colunas ao modelo",
            value=True,
            help="Ajuda o modelo a acertar filtros (ex.: as UFs que existem). "
            "Desligue se os dados forem sensíveis: aí só a estrutura sai do banco.",
        )
        st.caption(
            f"Limite de {settings.max_source_size_mb} MB somando os arquivos. "
            "Separador, codificação e tipos das colunas são detectados sozinhos."
        )
        submitted = st.form_submit_button(
            "Importar", type="primary", icon=":material/upload:"
        )

    if not submitted:
        return
    if not name.strip() or not files:
        st.warning("Informe o nome e ao menos um arquivo.")
        return

    request = CSVSourceRequest(
        name=name.strip(),
        # UploadedFile é um BytesIO: aceita seek, como o importador pede
        files=[CSVFile(f.name, f) for f in files],
        include_values=include_values,
    )
    try:
        with st.spinner("Importando e gerando o catálogo..."):
            result = service.add_source(request)
    except SourceError as error:
        st.error(str(error), icon=":material/error:")
        return

    rows = sum(t.rows for t in result.tables)
    skipped = sum(t.skipped_rows for t in result.tables)
    message = (
        f"'{result.source_name}' importada: {len(result.tables)} tabela(s), "
        f"{_number(rows)} linhas"
    )
    if skipped:
        message += f" ({_number(skipped)} com erro, ignoradas)"
    st.session_state.sources_flash = message
    st.session_state.select_source = result.source_id
    st.rerun()


def source_card(source: Source, *, active: bool) -> None:
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.markdown(f"### {source.name}", width="content")
            st.badge(source.kind.value.upper(), color="blue")
            if active:
                st.badge(
                    "Em uso", icon=":material/radio_button_checked:", color="green"
                )
            if not source.include_values:
                st.badge(
                    "Só estrutura",
                    icon=":material/lock:",
                    color="gray",
                    help="Os valores das colunas não são enviados ao modelo.",
                )

        try:
            catalog: Catalog = service.get_catalog(source.id)
        except SourceError as error:
            st.error(str(error))
            return

        rows = sum(t.estimated_rows or 0 for t in catalog.tables)
        columns = sum(len(t.columns) for t in catalog.tables)
        with st.container(horizontal=True):
            st.metric("Tabelas", len(catalog.tables), border=True)
            st.metric("Colunas", columns, border=True)
            st.metric("Linhas (aprox.)", _number(rows), border=True)

        st.caption(
            f"Schema `{source.schema_name or '—'}` · atualizada em "
            f"{source.updated_at:%d/%m/%Y %H:%M} · catálogo de "
            f"{catalog.generated_at:%d/%m/%Y %H:%M}"
        )

        with st.expander("Tabelas e catálogo", icon=":material/schema:"):
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "tabela": t.name,
                            "colunas": len(t.columns),
                            "linhas (aprox.)": t.estimated_rows,
                        }
                        for t in catalog.tables
                    ]
                ),
                hide_index=True,
            )
            st.caption("Catálogo enviado ao modelo junto com cada pergunta:")
            st.code(render_catalog(catalog), language="sql")

        with st.container(horizontal=True):
            if not active and st.button(
                "Usar esta fonte", key=f"use_{source.id}", icon=":material/forum:"
            ):
                st.session_state.select_source = source.id
                st.rerun()
            if st.button(
                "Atualizar catálogo", key=f"refresh_{source.id}", icon=":material/sync:"
            ):
                with st.spinner("Lendo a estrutura do banco..."):
                    service.refresh_catalog(source.id)
                st.session_state.sources_flash = (
                    f"Catálogo de '{source.name}' atualizado."
                )
                st.rerun()
            if st.button(
                "Excluir",
                key=f"delete_{source.id}",
                icon=":material/delete:",
                type="tertiary",
            ):
                confirm_delete(source)


sources = service.list_sources()
tab_list, tab_import = st.tabs(
    [
        f":material/database: Cadastradas ({len(sources)})",
        ":material/upload: Importar CSVs",
    ]
)

with tab_import:
    import_form()

with tab_list:
    if not sources:
        st.info("Nenhuma fonte ainda. Importe a primeira na aba ao lado.")
    active = st.session_state.get("source_id")
    for source in sources:
        source_card(source, active=source.id == active)
