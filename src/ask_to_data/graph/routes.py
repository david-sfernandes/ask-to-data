from typing import Literal

from ask_to_data.errors import ErrorKind
from ask_to_data.graph.state import GraphState

MAX_ATTEMPTS = 3


def _route[Route: str](
    state: GraphState, on_success: Route
) -> Route | Literal["generate_query", "handle_fail"]:
    if state.error is None:
        return on_success
    if state.error.kind == ErrorKind.INVALID and state.attempts < MAX_ATTEMPTS:
        return "generate_query"
    return "handle_fail"


def route_after_catalog(state: GraphState) -> Literal["generate_query", "handle_fail"]:
    return "handle_fail" if state.error else "generate_query"


def route_after_generation(
    state: GraphState,
) -> Literal["validate_query", "handle_fail"]:
    # Erro aqui é do LLM (nunca INVALID): não adianta tentar de novo no grafo,
    # o cliente do LangChain já repete as chamadas que falham por instabilidade
    return "handle_fail" if state.error else "validate_query"


def route_after_validation(
    state: GraphState,
) -> Literal["execute_query", "generate_query", "handle_fail"]:
    return _route(state, "execute_query")


def route_after_execution(
    state: GraphState,
) -> Literal["generate_response", "generate_query", "handle_fail"]:
    return _route(state, "generate_response")
