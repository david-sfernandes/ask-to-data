"""Fontes de dados: importar CSVs, ver o catálogo, atualizar e excluir."""

import pandas as pd
import streamlit as st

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

# Mensagem que precisa sobreviver ao st.rerun() (senão some na hora)
if flash := st.session_state.pop("sources_flash", None):
    st.success(flash)


@st.dialog("Excluir fonte")
def confirm_delete(source: Source) -> None:
    st.write(
        f"Excluir **{source.name}**? As tabelas importadas são apagadas; o "
        "histórico de perguntas fica, sem o vínculo com a fonte."
    )
    left, right = st.columns(2)
    if left.button("Excluir", type="primary", width="stretch"):
        try:
            service.delete_source(source.id)
        except SourceError as error:
            st.error(str(error))
            return
        st.session_state.sources_flash = f"Fonte '{source.name}' excluída."
        st.rerun()
    if right.button("Cancelar", width="stretch"):
        st.rerun()


with st.expander("Importar CSVs", expanded=not service.list_sources(), icon="📥"):
    with st.form("importar", clear_on_submit=True):
        name = st.text_input(
            "Nome da fonte",
            help="Vira o nome do schema. Importar com um nome que já existe "
            "substitui os dados dessa fonte.",
        )
        files = st.file_uploader(
            "Arquivos CSV (cada arquivo vira uma tabela)",
            type="csv",
            accept_multiple_files=True,
        )
        include_values = st.checkbox(
            "Enviar valores de exemplo das colunas ao modelo",
            value=True,
            help="Ajuda o modelo a acertar filtros (ex.: as UFs que existem). "
            "Desmarque se os dados forem sensíveis: aí só a estrutura sai do banco.",
        )
        st.caption(f"Limite: {settings.max_source_size_mb} MB somando os arquivos.")
        submitted = st.form_submit_button("Importar", type="primary")

    if submitted:
        if not name.strip() or not files:
            st.warning("Informe o nome e ao menos um arquivo.")
        else:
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
                st.error(str(error))
            else:
                rows = sum(t.rows for t in result.tables)
                skipped = sum(t.skipped_rows for t in result.tables)
                message = (
                    f"Fonte '{result.source_name}' importada (versão "
                    f"{result.version}): {len(result.tables)} tabela(s), {rows:,} "
                    "linhas".replace(",", ".")
                )
                if skipped:
                    message += f"; {skipped} linha(s) com erro ignoradas"
                st.session_state.sources_flash = message + "."
                st.session_state.select_source = result.source_id
                st.rerun()

sources = service.list_sources()
if not sources:
    st.info("Nenhuma fonte cadastrada.")
    st.stop()

st.subheader("Fontes cadastradas")
active = st.session_state.get("source_id")

for source in sources:
    label = f"{source.name}  ·  {source.kind.value.upper()}"
    with st.expander(label, expanded=source.id == active, icon="🗂️"):
        st.caption(
            f"Schema `{source.schema_name or '—'}` · criada em "
            f"{source.created_at:%d/%m/%Y %H:%M} · atualizada em "
            f"{source.updated_at:%d/%m/%Y %H:%M} · valores de exemplo: "
            f"{'sim' if source.include_values else 'não'}"
        )

        try:
            catalog = service.get_catalog(source.id)
        except SourceError as error:
            st.error(str(error))
            continue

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
        st.caption(f"Catálogo gerado em {catalog.generated_at:%d/%m/%Y %H:%M}")
        if st.toggle("Ver o catálogo enviado ao modelo", key=f"catalog_{source.id}"):
            st.code(render_catalog(catalog), language="sql")

        left, middle, right = st.columns(3)
        if left.button("Usar esta fonte", key=f"use_{source.id}"):
            st.session_state.select_source = source.id
            st.rerun()
        if middle.button("Atualizar catálogo", key=f"refresh_{source.id}"):
            with st.spinner("Lendo a estrutura do banco..."):
                service.refresh_catalog(source.id)
            st.session_state.sources_flash = f"Catálogo de '{source.name}' atualizado."
            st.rerun()
        if right.button("Excluir", key=f"delete_{source.id}"):
            confirm_delete(source)
