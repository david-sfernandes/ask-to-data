"""Testes do texto do catálogo para o prompt (sem banco)."""

from datetime import UTC, datetime

from ask_to_data.catalog.models import (
    Catalog,
    Column,
    ColumnRef,
    ColumnStats,
    Relation,
    RelationKind,
    Table,
)
from ask_to_data.catalog.render import render_catalog


def _catalog(**overrides) -> Catalog:
    clientes = Table(
        name="clientes",
        estimated_rows=50,
        columns=[
            Column(name="co_cliente", data_type="bigint", nullable=False),
            Column(
                name="uf",
                data_type="text",
                nullable=True,
                description="UF",
                stats=ColumnStats(
                    estimated_distinct=2,
                    common_values=["SP", "RJ"],
                    common_values_complete=True,
                ),
            ),
        ],
    )
    pedidos = Table(
        name="pedidos",
        description="Pedidos feitos",
        estimated_rows=500,
        columns=[
            Column(name="co_cliente", data_type="bigint", nullable=True),
            Column(
                name="mes",
                data_type="bigint",
                nullable=True,
                description="Mês",
                stats=ColumnStats(estimated_distinct=1, min_value="1", max_value="1"),
            ),
            Column(
                name="criado",
                data_type="date",
                nullable=True,
                stats=ColumnStats(
                    estimated_distinct=365,
                    null_fraction=0.75,
                    min_value="2024-01-01",
                    max_value="2024-12-30",
                ),
            ),
            Column(
                name="assunto",
                data_type="text",
                nullable=True,
                stats=ColumnStats(
                    estimated_distinct=40,
                    common_values=["Cobrança", "Qualidade, funcionamento e reparo"],
                ),
            ),
        ],
    )
    values = {
        "schema_name": "src_loja",
        "tables": [clientes, pedidos],
        "relations": [
            Relation(
                source=ColumnRef(table="pedidos", column="co_cliente"),
                target=ColumnRef(table="clientes", column="co_cliente"),
                kind=RelationKind.INFERRED,
            )
        ],
        "include_values": True,
        "generated_at": datetime(2026, 12, 27, tzinfo=UTC),
    }
    return Catalog.model_validate(values | overrides)


def _line(text: str, start: str) -> str:
    """A linha do texto que começa com `start` (sem os espaços da indentação)."""
    return next(
        line.strip() for line in text.splitlines() if line.strip().startswith(start)
    )


def test_formato_ddl_com_comentarios():
    text = render_catalog(_catalog())

    assert "CREATE TABLE src_loja.clientes (" in text
    assert "-- pedidos: ~500 linhas\n-- Pedidos feitos\nCREATE TABLE" in text
    # Vírgula entre colunas, nenhuma depois da última
    assert _line(text, "co_cliente bigint,") == "co_cliente bigint,"
    assert _line(text, "uf text") == "uf text  -- valores: 'SP', 'RJ'"


def test_lista_completa_parcial_e_valor_unico():
    text = render_catalog(_catalog())

    # Lista parcial: contagem + literais SQL (a vírgula do valor fica dentro)
    assert _line(text, "assunto") == (
        "assunto text  -- 40 distintos; mais comuns: 'Cobrança', "
        "'Qualidade, funcionamento e reparo'"
    )
    # Um valor só: "sempre", sem contagem nem intervalo
    assert _line(text, "mes") == 'mes bigint,  -- "Mês"; sempre 1'


def test_intervalo_e_coluna_geralmente_vazia():
    text = render_catalog(_catalog())

    assert _line(text, "criado") == (
        "criado date,  -- 365 distintos; de 2024-01-01 a 2024-12-30; "
        "geralmente vazia (75% nulos)"
    )


def test_descricao_igual_ao_nome_nao_se_repete():
    text = render_catalog(_catalog())

    assert '"UF"' not in text


def test_relacoes():
    text = render_catalog(_catalog())

    assert (
        "--   pedidos.co_cliente = clientes.co_cliente "
        "(inferida pelo nome, confira antes de usar)"
    ) in text


def test_filtro_de_tabelas_leva_so_as_relacoes_entre_elas():
    text = render_catalog(_catalog(), tables={"pedidos"})

    assert "src_loja.pedidos" in text
    assert "src_loja.clientes" not in text
    assert "Relações" not in text


def test_valores_com_aspas_quebra_de_linha_ou_longos():
    stats = ColumnStats(
        estimated_distinct=3,
        common_values=["D'Ávila", "linha 1\nlinha 2", "x" * 200],
    )
    table = Table(
        name="t",
        columns=[Column(name="nome", data_type="text", nullable=True, stats=stats)],
    )

    text = render_catalog(_catalog(tables=[table], relations=[]))

    assert _line(text, "nome") == "nome text  -- 3 distintos; mais comuns: 'D''Ávila'"


def test_nome_que_precisa_de_aspas():
    table = Table(
        name="Vendas 2024",
        columns=[Column(name="ValorTotal", data_type="numeric", nullable=True)],
    )

    text = render_catalog(_catalog(tables=[table], relations=[]))

    assert 'CREATE TABLE src_loja."Vendas 2024" (' in text
    assert '"ValorTotal" numeric' in text


def test_aviso_de_amostra_conforme_a_opcao_de_valores():
    with_values = render_catalog(_catalog())
    without = render_catalog(_catalog(include_values=False))

    assert "-- Contagens, valores e intervalos vêm de uma amostra" in with_values
    assert "-- Contagens vêm de uma amostra" in without
