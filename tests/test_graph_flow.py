"""Testes de integração do grafo inteiro, com LLMs falsos.

O banco é de verdade (fonte de teste criada pelo service, com catálogo),
mas o LLM não: cada teste diz o que o "modelo" responde em cada chamada, e
confere o caminho que o grafo seguiu. Nenhuma chamada ao Gemini.
"""

from collections.abc import Callable
from typing import Any, cast

import httpx
import pytest
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_google_genai.chat_models import ChatGoogleGenerativeAIError

from ask_to_data.config import get_settings
from ask_to_data.errors import ErrorKind
from ask_to_data.graph.build import build_graph
from ask_to_data.graph.nodes import FALLBACK_ANSWER
from ask_to_data.graph.routes import MAX_ATTEMPTS
from ask_to_data.graph.state import GraphState
from ask_to_data.graph.types import AnswerOutput, ChartSpec, SQLOutput
from ask_to_data.sources.csv.types import CSVFile
from ask_to_data.sources.service import SourceService
from ask_to_data.sources.types import CSVSourceRequest

pytestmark = pytest.mark.db

NAME = "teste_grafo"
MISSING_ID = 2_000_000_000

VENDAS = "marca;uf;qtd\nCLARO;SP;5\nVIVO;RJ;3\nCLARO;RJ;2\n"

TOTAL_SQL = (
    "SELECT marca, SUM(qtd) AS total FROM vendas GROUP BY marca ORDER BY total DESC"
)
TOTAL_ROWS = [("CLARO", 7), ("VIVO", 3)]


class FakeModel:
    """Faz o papel do modelo já "amarrado" ao formato (with_structured_output):
    devolve as respostas na ordem; uma exceção na lista é levantada."""

    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[Any] = []

    def invoke(self, messages: Any) -> Any:
        self.calls.append(messages)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeLLM:
    """O BaseChatModel que o build_graph recebe: entrega um FakeModel por formato."""

    def __init__(self, sql: FakeModel, answer: FakeModel) -> None:
        self.models = {SQLOutput: sql, AnswerOutput: answer}

    def with_structured_output(self, schema: type) -> FakeModel:
        return self.models[schema]


@pytest.fixture(scope="module")
def source_id(engine) -> Any:
    service = SourceService(engine, get_settings())
    for source in service.list_sources():
        if source.name == NAME:
            service.delete_source(source.id)
    result = service.add_source(
        CSVSourceRequest(
            name=NAME, files=[CSVFile.from_bytes("vendas.csv", VENDAS.encode())]
        )
    )
    yield result.source_id
    service.delete_source(result.source_id)


Run = Callable[..., tuple[dict[str, Any], FakeModel, FakeModel]]


@pytest.fixture
def run(engine, source_id) -> Run:
    """Roda o grafo com as respostas dadas; devolve o estado final e os modelos."""

    def go(
        sql: list[Any],
        answer: list[Any] | None = None,
        *,
        source: int | None = None,
    ) -> tuple[dict[str, Any], FakeModel, FakeModel]:
        sql_model = FakeModel(sql)
        answer_model = FakeModel(
            answer if answer is not None else [AnswerOutput(answer="ok", charts=[])]
        )
        settings = get_settings()
        graph = build_graph(
            SourceService(engine, settings),
            cast(BaseChatModel, FakeLLM(sql_model, answer_model)),
            settings,
        )
        # A entrada é o próprio GraphState (tipado); a saída é um dict com os
        # campos que os nós escreveram
        state = graph.invoke(
            GraphState(
                question="qual marca vendeu mais?", source_id=source or source_id
            )
        )
        return state, sql_model, answer_model

    return go


def _sql(sql: str) -> SQLOutput:
    return SQLOutput(sql=sql, explanation="explicação")


# --- caminho feliz -------------------------------------------------------------


def test_pergunta_respondida(run):
    charts = [
        ChartSpec(type="bar", x="marca", y="total", title="Total"),
        ChartSpec(type="bar", x="marca", y="nao_existe", title="Inválido"),
    ]
    state, sql_model, _ = run(
        [_sql(TOTAL_SQL)], [AnswerOutput(answer="CLARO vendeu mais.", charts=charts)]
    )

    assert state["error"] is None
    assert state["attempts"] == 1
    assert state["answer"] == "CLARO vendeu mais."
    assert state["result"].rows == TOTAL_ROWS
    assert all(
        isinstance(total, int) for _, total in state["result"].rows
    )  # sem Decimal
    assert [c.title for c in state["charts"]] == ["Total"]  # o inválido foi descartado
    assert "src_teste_grafo.vendas" in state["validated_sql"]  # schema da fonte
    assert len(sql_model.calls) == 1


# --- correção ------------------------------------------------------------------


def test_erro_de_validacao_volta_ao_llm_com_o_erro(run):
    state, sql_model, _ = run([_sql("SELECT marcas FROM vendas"), _sql(TOTAL_SQL)])

    assert state["error"] is None
    assert state["attempts"] == 2
    assert state["result"].rows == TOTAL_ROWS
    retry = sql_model.calls[1][1].content
    assert "SELECT marcas FROM vendas" in retry
    assert "marcas" in retry and "falhou" in retry


def test_erro_de_execucao_volta_ao_llm(run):
    state, sql_model, _ = run([_sql("SELECT 1 / 0 AS total"), _sql(TOTAL_SQL)])

    assert state["error"] is None
    assert state["attempts"] == 2
    assert "SELECT 1 / 0" in sql_model.calls[1][1].content


def test_tentativas_esgotadas(run):
    state, sql_model, answer_model = run(
        [_sql("SELECT marcas FROM vendas")] * MAX_ATTEMPTS
    )

    assert state["error"].kind == ErrorKind.INVALID
    assert state["attempts"] == MAX_ATTEMPTS
    assert f"{MAX_ATTEMPTS} tentativas" in state["answer"]
    assert len(sql_model.calls) == MAX_ATTEMPTS
    assert answer_model.calls == []  # a falha não chama o LLM


# --- encerra sem nova tentativa -------------------------------------------------


def test_seguranca_encerra_na_hora(run):
    state, _, answer_model = run([_sql("DELETE FROM vendas")])

    assert state["error"].kind == ErrorKind.SECURITY
    assert state["attempts"] == 1
    assert "leitura" in state["answer"]
    assert state.get("result") is None
    assert answer_model.calls == []


def test_fonte_inexistente(run):
    state, sql_model, _ = run([_sql(TOTAL_SQL)], source=MISSING_ID)

    assert state["error"].kind == ErrorKind.INFRASTRUCTURE
    assert str(MISSING_ID) in state["answer"]
    assert sql_model.calls == []  # nem chegou a gerar SQL


# --- falhas do LLM -------------------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [
        ChatGoogleGenerativeAIError("cota esgotada"),
        OutputParserException("fora do formato"),
        httpx.ConnectError("sem rede"),
        None,  # modelo não respondeu no formato: with_structured_output devolve None
    ],
    ids=["provedor", "formato", "rede", "none"],
)
def test_llm_falha_ao_gerar_sql(run, failure):
    state, _, _ = run([failure])

    assert state["error"].kind == ErrorKind.INFRASTRUCTURE
    assert "modelo de linguagem" in state["answer"]
    assert state.get("validated_sql") is None
    assert state["attempts"] == 1  # a chamada falha também conta


@pytest.mark.parametrize(
    "failure", [httpx.ReadTimeout("lento"), None], ids=["rede", "none"]
)
def test_llm_falha_ao_responder_mantem_o_resultado(run, failure):
    state, _, _ = run([_sql(TOTAL_SQL)], [failure])

    assert state["error"] is None
    assert state["answer"] == FALLBACK_ANSWER
    assert state["result"].rows == TOTAL_ROWS
    assert state["charts"] == []


def test_bug_no_codigo_nao_vira_mensagem_amigavel(run):
    """Só as falhas do provedor são tratadas: um erro de programação estoura."""
    with pytest.raises(KeyError):
        run([KeyError("bug")])
