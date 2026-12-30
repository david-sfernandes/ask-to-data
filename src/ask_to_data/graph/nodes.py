from typing import Any

from langchain_core.language_models.base import LanguageModelInput
from langchain_core.runnables import Runnable

from ask_to_data.config import Settings
from ask_to_data.graph.state import GraphState
from ask_to_data.sources.service import SourceService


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

    def load_catalog(self, state: GraphState):
        pass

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
