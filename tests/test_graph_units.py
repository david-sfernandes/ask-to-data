"""Testes das partes puras do grafo (sem banco e sem LLM): roteamento,
validação de gráficos, conversão do resultado, mensagens de falha e prompts."""

from datetime import UTC, date, datetime
from decimal import Decimal
from math import isnan

import pytest

from ask_to_data.catalog.models import Catalog, Column, Table
from ask_to_data.errors import ErrorKind
from ask_to_data.graph.nodes import _failure_message, _plain, _plain_result
from ask_to_data.graph.prompt import (
    ANSWER_MAX_ROWS,
    build_answer_messages,
    build_sql_messages,
)
from ask_to_data.graph.routes import (
    MAX_ATTEMPTS,
    route_after_catalog,
    route_after_execution,
    route_after_generation,
    route_after_validation,
)
from ask_to_data.graph.state import GraphState
from ask_to_data.graph.types import ChartSpec, ErrorInfo
from ask_to_data.graph.validation import MAX_CHARTS, valid_charts
from ask_to_data.query.executor import QueryResult


def _state(**values) -> GraphState:
    return GraphState(question="q", source_id=1, **values)


def _error(kind: ErrorKind) -> ErrorInfo:
    return ErrorInfo(kind=kind, message="detalhe")


# --- roteamento ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("route", "success"),
    [
        (route_after_validation, "execute_query"),
        (route_after_execution, "generate_response"),
    ],
)
class TestRotaDepoisDeConferir:
    """A mesma regra depois de validar e depois de executar."""

    def test_sem_erro_segue(self, route, success):
        assert route(_state(attempts=1)) == success

    def test_invalido_com_tentativa_volta_ao_llm(self, route, success):
        state = _state(attempts=MAX_ATTEMPTS - 1, error=_error(ErrorKind.INVALID))
        assert route(state) == "generate_query"

    def test_invalido_sem_tentativa_encerra(self, route, success):
        state = _state(attempts=MAX_ATTEMPTS, error=_error(ErrorKind.INVALID))
        assert route(state) == "handle_fail"

    @pytest.mark.parametrize(
        "kind", [ErrorKind.SECURITY, ErrorKind.TIMEOUT, ErrorKind.INFRASTRUCTURE]
    )
    def test_outros_erros_encerram_mesmo_com_tentativas(self, route, success, kind):
        assert route(_state(attempts=1, error=_error(kind))) == "handle_fail"


def test_rotas_de_catalogo_e_geracao():
    failed = _state(error=_error(ErrorKind.INFRASTRUCTURE))

    assert route_after_catalog(_state()) == "generate_query"
    assert route_after_catalog(failed) == "handle_fail"
    assert route_after_generation(_state()) == "validate_query"
    assert route_after_generation(failed) == "handle_fail"


# --- gráficos ------------------------------------------------------------------

RESULT = QueryResult(
    columns=["marca", "uf", "total", "media", "codigo"],
    rows=[
        ("CLARO", "SP", 10, 1.5, "001"),
        ("VIVO", "RJ", None, 2.5, "002"),  # nulo não tira "total" dos números
        ("TIM", "SP", 7, 0.5, "003"),
    ],
    truncated=False,
)


def _chart(**values) -> ChartSpec:
    return ChartSpec.model_validate({"type": "bar", "title": "t"} | values)


def test_grafico_valido_passa():
    chart = _chart(x="marca", y="total", color="uf")

    assert valid_charts([chart], RESULT) == [chart]


@pytest.mark.parametrize(
    "values",
    [
        {"x": "marca", "y": "nao_existe"},
        {"x": "nao_existe", "y": "total"},
        {"x": "marca", "y": "total", "color": "nao_existe"},
        {"x": "total", "y": "total"},
        {"x": "marca", "y": "uf"},  # y texto
        {"x": "marca", "y": "codigo"},  # texto com cara de número continua texto
        {"type": "scatter", "x": "marca", "y": "total"},  # scatter: x numérico
    ],
)
def test_grafico_invalido_e_descartado(values):
    assert valid_charts([_chart(**values)], RESULT) == []


def test_no_maximo_tres_graficos():
    charts = [_chart(x="marca", y="total", title=str(i)) for i in range(5)]

    assert len(valid_charts(charts, RESULT)) == MAX_CHARTS


def test_resultado_vazio_nao_tem_grafico():
    empty = QueryResult(columns=["marca", "total"], rows=[], truncated=False)

    assert valid_charts([_chart(x="marca", y="total")], empty) == []


# --- conversão do resultado ----------------------------------------------------


def test_decimal_vira_int_ou_float():
    assert _plain(Decimal(12749)) == 12749
    assert isinstance(_plain(Decimal(12749)), int)
    assert _plain(Decimal("12.50")) == 12.5
    assert _plain(Decimal("Infinity")) == float("inf")
    assert isnan(_plain(Decimal("NaN")))


def test_outros_valores_ficam_como_estao():
    """Datas continuam date: o pandas e o Streamlit entendem direto."""
    assert _plain(date(2025, 1, 1)) == date(2025, 1, 1)
    assert _plain("SP") == "SP"
    assert _plain(None) is None


def test_plain_result_converte_todas_as_linhas():
    result = QueryResult(
        columns=["uf", "total"],
        rows=[("SP", Decimal(3)), ("RJ", Decimal("1.5"))],
        truncated=True,
    )

    plain = _plain_result(result)

    assert plain.rows == [("SP", 3), ("RJ", 1.5)]
    assert plain.columns == ["uf", "total"]
    assert plain.truncated


# --- mensagens de falha --------------------------------------------------------


def test_mensagens_por_tipo_de_erro():
    invalid = _failure_message(ErrorInfo(ErrorKind.INVALID, "Coluna x"), attempts=3)
    security = _failure_message(ErrorInfo(ErrorKind.SECURITY, "DELETE"), attempts=1)
    timeout = _failure_message(ErrorInfo(ErrorKind.TIMEOUT, "demorou"), attempts=1)

    assert "3 tentativas" in invalid and "Coluna x" in invalid
    assert "leitura" in security and "DELETE" in security
    assert timeout == "demorou"  # já escrita para o usuário pelo executor


# --- prompts -------------------------------------------------------------------

CATALOG = Catalog(
    schema_name="src_loja",
    tables=[
        Table(
            name="vendas", columns=[Column(name="uf", data_type="text", nullable=True)]
        )
    ],
    include_values=True,
    generated_at=datetime.now(UTC),
)


def test_prompt_de_sql_tem_catalogo_e_pergunta():
    system, human = build_sql_messages("quantas vendas em SP?", CATALOG)

    assert "SELECT" in system.content
    assert "CREATE TABLE src_loja.vendas" in human.content
    assert "quantas vendas em SP?" in human.content
    assert "falhou" not in human.content  # primeira tentativa: sem correção


def test_prompt_de_correcao_traz_sql_e_erro():
    _, human = build_sql_messages(
        "q",
        CATALOG,
        previous_sql="SELECT ufs FROM vendas",
        error=ErrorInfo(ErrorKind.INVALID, "Coluna inválida: ufs"),
    )

    assert "A consulta anterior falhou" in human.content
    assert "SELECT ufs FROM vendas" in human.content
    assert "Coluna inválida: ufs" in human.content


def test_prompt_de_resposta_limita_as_linhas():
    rows = [(f"m{i}", i) for i in range(ANSWER_MAX_ROWS + 10)]
    result = QueryResult(columns=["marca", "total"], rows=rows, truncated=True)

    _, human = build_answer_messages("q", "SELECT 1", "explica", result)

    text = str(human.content)
    assert f'"marca": "m{ANSWER_MAX_ROWS - 1}"' in text
    assert f'"marca": "m{ANSWER_MAX_ROWS}"' not in text
    assert f"mostrando as primeiras {ANSWER_MAX_ROWS}" in text
    assert "AVISO" in text


def test_prompt_de_resposta_com_resultado_vazio():
    empty = QueryResult(columns=["total"], rows=[], truncated=False)

    _, human = build_answer_messages("q", "SELECT 1", None, empty)

    assert "nenhuma linha" in str(human.content)
