import logging
from typing import Any

import psycopg
from langchain_core.language_models.base import LanguageModelInput
from langchain_core.runnables import Runnable
from sqlalchemy.exc import SQLAlchemyError

from ask_to_data.config import Settings
from ask_to_data.errors.ErrorInfo import ErrorInfo
from ask_to_data.errors.ErrorKind import ErrorKind
from ask_to_data.errors.SourceError import SourceError
from ask_to_data.graph.state import GraphState
from ask_to_data.sources.service import SourceService

logging.basicConfig(
    filename="nodes.py",
    filemode="a",
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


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
            return {"error": ErrorInfo(ErrorKind.INFRASTRUCTURE, str(error))}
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

    def generate_query(self, state: GraphState):
        pass

    def validate_query(self, state: GraphState):
        pass

    def execute_query(self, state: GraphState):
        pass

    def generate_response(self, state: GraphState):
        pass

    def handle_fail(self, state: GraphState):
        pass
