"""Fontes de dados: importar CSVs, conectar um Postgres, ver o catálogo,
atualizar e excluir."""

import pandas as pd
import streamlit as st
from pydantic import SecretStr, ValidationError

from ask_to_data.catalog.models import Catalog
from ask_to_data.catalog.render import render_catalog
from ask_to_data.config import get_settings
from ask_to_data.db.models import Source, SourceKind
from ask_to_data.errors import SourceError
from ask_to_data.sources.csv.types import CSVFile
from ask_to_data.sources.secrets import KEY_HELP, has_key
from ask_to_data.sources.types import CSVSourceRequest, PostgresSourceRequest, SSLMode
from ask_to_data.ui.resources import get_service

service = get_service()
settings = get_settings()

st.title("Fontes")
st.caption(
    "Uma fonte é uma pasta de CSVs (cada arquivo vira uma tabela) ou um schema "
    "de um banco Postgres."
)

# Mensagens que precisam sobreviver ao st.rerun() (senão somem na hora)
if flash := st.session_state.pop("sources_flash", None):
    st.toast(flash, icon=":material/check_circle:")
if warning := st.session_state.pop("sources_warning", None):
    st.warning(warning, icon=":material/edit_note:")

TAB_LIST = ":material/database: Cadastradas"
TAB_IMPORT = ":material/upload: Importar CSVs"
TAB_CONNECT = ":material/lan: Conectar Postgres"

# Depois de um cadastro com sucesso, o formulário de conexão volta vazio (a
# senha não fica na tela): as chaves dos campos ganham outro número, e o
# Streamlit cria campos novos. Apagar as chaves do session_state não basta,
# porque o navegador guarda o que foi digitado. Com erro, os campos ficam,
# para corrigir só o que faltou.
form_generation: int = st.session_state.setdefault("pg_form_generation", 0)


def field_key(name: str) -> str:
    return f"pg_{name}_{form_generation}"


def go_to_list() -> None:
    """Depois de cadastrar, volta para a lista (aplicado antes do st.tabs, no
    próximo rerun: o valor de um widget não muda depois de criado)."""
    st.session_state.sources_go_to = TAB_LIST


def _number(value: int) -> str:
    return f"{value:,}".replace(",", ".")


@st.dialog("Excluir fonte")
def confirm_delete(source: Source) -> None:
    if source.kind == SourceKind.POSTGRES:
        what = "O cadastro e a senha salva são apagados; o banco externo não é tocado."
    else:
        what = "As tabelas importadas são apagadas."
    st.write(
        f"Excluir **{source.name}**? {what} O histórico de perguntas fica, sem o "
        "vínculo com a fonte."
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
    go_to_list()
    st.rerun()


SSL_MODES: list[SSLMode] = ["prefer", "require", "verify-ca", "verify-full", "disable"]


def connect_form() -> None:
    if not has_key(settings):
        st.info(
            "Para conectar um banco externo, a aplicação precisa de uma chave "
            f"para criptografar a senha. {KEY_HELP} Depois reinicie a aplicação.",
            icon=":material/key:",
        )
        return

    with st.form("conectar", border=False):
        name = st.text_input(
            "Nome da fonte", placeholder="ex.: vendas_producao", key=field_key("name")
        )
        left, right = st.columns([3, 1])
        host = left.text_input(
            "Host", placeholder="ex.: db.empresa.com", key=field_key("host")
        )
        port = right.number_input(
            "Porta", min_value=1, max_value=65535, value=5432, key=field_key("port")
        )
        left, right = st.columns(2)
        database = left.text_input("Banco", key=field_key("database"))
        schema = right.text_input("Schema", value="public", key=field_key("schema"))
        left, right = st.columns(2)
        user = left.text_input("Usuário", key=field_key("user"))
        password = right.text_input("Senha", type="password", key=field_key("password"))
        sslmode = st.selectbox(
            "SSL",
            SSL_MODES,
            key=field_key("ssl"),
            help="prefer: usa SSL se o servidor oferecer. Em servidor na internet, "
            "use require ou verify-full.",
        )
        include_values = st.toggle(
            "Enviar valores de exemplo das colunas ao modelo",
            value=False,
            key=field_key("values"),
            help="Desligado por padrão em banco externo: só a estrutura sai do banco.",
        )
        st.caption(
            ":material/lock: A senha é guardada criptografada. As consultas são "
            "sempre só de leitura; mesmo assim, prefira um usuário só com SELECT."
        )
        submitted = st.form_submit_button(
            "Conectar", type="primary", icon=":material/power:"
        )

    if not submitted:
        return
    try:
        request = PostgresSourceRequest(
            name=name,
            host=host,
            port=int(port),
            database=database,
            user=user,
            password=SecretStr(password),
            schema_name=schema,
            sslmode=sslmode,
            include_values=include_values,
        )
    except ValidationError:
        st.warning("Preencha nome, host, banco, usuário e schema.")
        return
    try:
        with st.spinner("Conectando e lendo a estrutura..."):
            result = service.add_source(request)
    except SourceError as error:
        st.error(str(error), icon=":material/error:")
        return

    st.session_state.sources_flash = (
        f"'{result.source_name}' conectada: {len(result.tables)} tabela(s)"
    )
    if result.write_privileges:
        st.session_state.sources_warning = (
            f"A credencial de '{result.source_name}' pode gravar no banco. As "
            "consultas continuam só de leitura (o validador aceita só SELECT e a "
            "transação é READ ONLY), mas o ideal é um usuário só com SELECT."
        )
    st.session_state.select_source = result.source_id
    st.session_state.pg_form_generation = form_generation + 1
    go_to_list()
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

        if (connection := source.connection) is not None:
            where = (
                f"`{connection.username}@{connection.host}:{connection.port}/"
                f"{connection.database}` · schema `{connection.schema_name}`"
            )
        else:
            where = f"Schema `{source.schema_name or '—'}`"
        st.caption(
            f"{where} · atualizada em "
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
                try:
                    with st.spinner("Lendo a estrutura do banco..."):
                        service.refresh_catalog(source.id)
                except SourceError as error:
                    st.error(str(error), icon=":material/error:")
                    return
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
if tab := st.session_state.pop("sources_go_to", None):
    st.session_state.sources_tab = tab
# Rótulos fixos (sem a contagem): a aba aberta é guardada pelo rótulo
tab_list, tab_import, tab_connect = st.tabs(
    [TAB_LIST, TAB_IMPORT, TAB_CONNECT], key="sources_tab", on_change="rerun"
)

with tab_import:
    import_form()

with tab_connect:
    connect_form()

with tab_list:
    if not sources:
        st.info(
            "Nenhuma fonte ainda. Importe CSVs ou conecte um banco nas abas ao lado."
        )
    active = st.session_state.get("source_id")
    for source in sources:
        source_card(source, active=source.id == active)
