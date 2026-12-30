from langchain_core.language_models import BaseChatModel
from langgraph.graph import END, START, StateGraph

from ask_to_data.config import Settings
from ask_to_data.graph.nodes import GraphNodes
from ask_to_data.graph.routes import (
    route_after_catalog,
    route_after_execution,
    route_after_generation,
    route_after_validation,
)
from ask_to_data.graph.state import GraphState
from ask_to_data.graph.types import AnswerOutput, SQLOutput
from ask_to_data.sources.service import SourceService


def build_graph(service: SourceService, llm: BaseChatModel, settings: Settings):
    sql_llm = llm.with_structured_output(SQLOutput)
    answer_llm = llm.with_structured_output(AnswerOutput)

    nodes = GraphNodes(service, sql_llm, answer_llm, settings)

    builder = StateGraph(GraphState)
    builder.add_node("load_catalog", nodes.load_catalog)
    builder.add_node("generate_query", nodes.generate_query)
    builder.add_node("validate_query", nodes.validate_query)
    builder.add_node("execute_query", nodes.execute_query)
    builder.add_node("generate_response", nodes.generate_response)
    builder.add_node("handle_fail", nodes.handle_fail)

    builder.add_edge(START, "load_catalog")
    builder.add_conditional_edges("load_catalog", route_after_catalog)
    builder.add_conditional_edges("generate_query", route_after_generation)
    builder.add_conditional_edges("validate_query", route_after_validation)
    builder.add_conditional_edges("execute_query", route_after_execution)
    builder.add_edge("generate_response", END)
    builder.add_edge("handle_fail", END)
    return builder.compile()
