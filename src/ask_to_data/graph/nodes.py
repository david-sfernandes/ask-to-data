import logging
from decimal import Decimal
from typing import Any

import psycopg
from langchain_core.language_models.base import LanguageModelInput
from langchain_core.runnables import Runnable
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from ask_to_data.config import Settings
from ask_to_data.errors import ErrorKind, QueryError, SourceError
from ask_to_data.graph.llm import LLM_ERRORS
from ask_to_data.graph.prompt import build_answer_messages, build_sql_messages
from ask_to_data.graph.state import GraphState
from ask_to_data.graph.types import AnswerOutput, ErrorInfo, SQLOutput
from ask_to_data.graph.validation import valid_charts
from ask_to_data.query.executor import QueryResult
from ask_to_data.query.executor import execute_query as run_query
from ask_to_data.query.validator import validate_sql
from ask_to_data.sources.connections import readonly_connection
from ask_to_data.sources.service import SourceService

logger = logging.getLogger(__name__)

FALLBACK_ANSWER = (
    "Não consegui resumir o resultado agora; veja a tabela e a consulta abaixo."
)


class GraphNodes:
    def __init__(
        self,
        service: SourceService,
        sql_llm: Runnable[LanguageModelInput, Any],
        answer_llm: Runnable[LanguageModelInput, Any],
        settings: Settings,
    ) -> None:
        self.service = service
        self.sql_llm = sql_llm
        self.answer_llm = answer_llm
        self.settings = settings

    def load_catalog(self, state: GraphState) -> dict[str, Any]:
        try:
            catalog = self.service.get_catalog(state.source_id)
        except SourceError as error:
            # Mensagem de domínio, já escrita para o usuário
            return {"error": ErrorInfo.infrastructure(str(error))}
        except SQLAlchemyError, psycopg.Error:
            # Detalhe técnico vai para o log, não para a tela
            logger.exception(
                "Falha ao carregar o catálogo da fonte %s", state.source_id
            )
            return {
                "error": ErrorInfo.infrastructure(
                    "Não foi possível acessar o banco de dados. Confira se ele está rodando.",
                )
            }
        return {"catalog": catalog}

    def generate_query(self, state: GraphState) -> dict[str, Any]:
        assert state.catalog is not None
        messages = build_sql_messages(
            state.question,
            state.catalog,
            previous_sql=state.generated_sql,
            error=state.error,
        )
        try:
            # ValidationError: o modelo respondeu fora do formato do SQLOutput
            # (ou não respondeu: with_structured_output devolve None)
            output = SQLOutput.model_validate(self.sql_llm.invoke(messages))
        except (*LLM_ERRORS, ValidationError):
            logger.exception(
                "Falha do LLM ao gerar o SQL (tentativa %s)", state.attempts + 1
            )
            return {
                # A chamada aconteceu: conta como tentativa, para o log e a
                # interface mostrarem o que houve
                "attempts": state.attempts + 1,
                "error": ErrorInfo.infrastructure(
                    "Não foi possível falar com o modelo de linguagem. "
                    "Tente de novo em instantes."
                ),
            }
        return {
            "generated_sql": output.sql,
            "explanation": output.explanation,
            "attempts": state.attempts + 1,
            "error": None,
            "validated_sql": None,
        }

    def validate_query(self, state: GraphState) -> dict[str, Any]:
        assert state.generated_sql is not None and state.catalog is not None
        try:
            validated_sql = validate_sql(sql=state.generated_sql, catalog=state.catalog)
        except QueryError as e:
            error = ErrorInfo.from_error(e)
            return {"validated_sql": None, "error": error}
        return {"validated_sql": validated_sql}

    def execute_query(self, state: GraphState) -> dict[str, Any]:
        assert state.validated_sql is not None
        try:
            source = self.service.get_source(state.source_id)
            with readonly_connection(self.settings, source) as conn:
                result = run_query(conn, sql=state.validated_sql)
        except QueryError as error:
            return {"error": ErrorInfo.from_error(error)}
        except SourceError as error:
            return {"error": ErrorInfo.infrastructure(str(error))}
        except SQLAlchemyError, psycopg.Error:
            logger.exception(
                "Falha ao executar a consulta da fonte %s", state.source_id
            )
            return {
                "error": ErrorInfo.infrastructure(
                    "Não foi possível acessar o banco de dados."
                )
            }
        return {"result": _plain_result(result)}

    def generate_response(self, state: GraphState) -> dict[str, Any]:
        assert state.validated_sql is not None and state.result is not None
        messages = build_answer_messages(
            state.question, state.validated_sql, state.explanation, state.result
        )
        try:
            output = AnswerOutput.model_validate(self.answer_llm.invoke(messages))
        except (*LLM_ERRORS, ValidationError):
            # A consulta já deu certo: em vez de encerrar com erro, a resposta
            # fica sem resumo e a interface mostra a tabela e o SQL normalmente
            logger.exception("Falha do LLM ao resumir o resultado")
            return {"answer": FALLBACK_ANSWER, "charts": []}
        return {
            "answer": output.answer,
            "charts": valid_charts(output.charts, state.result),
        }

    def handle_fail(self, state: GraphState) -> dict[str, Any]:
        """Transforma o erro numa resposta para o usuário. Sem LLM: é texto fixo
        por tipo de erro, sem custo e sem mandar nada para fora.

        O error continua no estado: a interface pode mostrar o detalhe técnico
        (e o SQL gerado) separado da mensagem.
        """
        error = state.error
        if error is None:  # não deveria acontecer: o roteamento só chega aqui com erro
            logger.error("handle_fail sem erro no estado: %r", state)
            return {"answer": "Não foi possível responder à pergunta."}

        if error.kind == ErrorKind.SECURITY:
            # Registro de auditoria: pergunta e SQL que tentaram algo proibido
            logger.warning(
                "Consulta bloqueada por segurança. Pergunta: %r SQL: %r Motivo: %s",
                state.question,
                state.generated_sql,
                error.message,
            )
        return {"answer": _failure_message(error, state.attempts)}


def _failure_message(error: ErrorInfo, attempts: int) -> str:
    match error.kind:
        case ErrorKind.INVALID:
            # Só chega aqui com as tentativas esgotadas: as outras voltaram ao LLM
            return (
                f"Não consegui montar uma consulta válida para essa pergunta "
                f"em {attempts} tentativa{'s' if attempts != 1 else ''}. Tente "
                "reformular, citando as informações que quer ver "
                f"(último erro: {error.message})"
            )
        case ErrorKind.SECURITY:
            return (
                "Essa pergunta levaria a uma operação que não é permitida: esta "
                "ferramenta só faz consultas de leitura nos dados da fonte "
                f"selecionada. ({error.message})"
            )
        case ErrorKind.TIMEOUT | ErrorKind.INFRASTRUCTURE:
            # Mensagens já escritas para o usuário (executor e nós)
            return error.message


def _plain_result(result: QueryResult) -> QueryResult:
    """Decimal vira int/float: o pandas, o Streamlit e o json.dumps do prompt
    tratam Decimal como objeto, não como número."""
    rows = [tuple(_plain(value) for value in row) for row in result.rows]
    return QueryResult(columns=result.columns, rows=rows, truncated=result.truncated)


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        if not value.is_finite():  # NaN, Infinity
            return float(value)
        return int(value) if value == value.to_integral_value() else float(value)
    return value
