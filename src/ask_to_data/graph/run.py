"""Ponto de entrada único do grafo: "responder pergunta" (plano, seção 4).

A interface, o CLI e a avaliação chamam answer_question; nenhum deles chama
graph.invoke direto. Assim o log é sempre gravado e a saída tem sempre o
mesmo formato.
"""

import logging
import time
from dataclasses import dataclass

from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ask_to_data.graph.state import GraphState
from ask_to_data.history.store import save_question_log

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Answer:
    state: GraphState
    """Estado final: SQL, resultado, resposta, gráficos ou o erro."""
    duration_ms: int
    log_id: int | None
    """Id em app.question_logs; None se a gravação do log falhou."""


def answer_question(
    graph: CompiledStateGraph,
    engine: Engine,
    *,
    question: str,
    source_id: int,
    llm_model: str,
) -> Answer:
    start = time.perf_counter()
    output = graph.invoke(GraphState(question=question, source_id=source_id))
    duration_ms = round((time.perf_counter() - start) * 1000)

    # O invoke devolve um dict só com os campos que os nós escreveram; de
    # volta para o dataclass, os que faltam ficam com o valor padrão
    state = GraphState(**output)
    return Answer(
        state=state,
        duration_ms=duration_ms,
        log_id=_save_log(engine, state, llm_model=llm_model, duration_ms=duration_ms),
    )


def _save_log(
    engine: Engine, state: GraphState, *, llm_model: str, duration_ms: int
) -> int | None:
    # Falhar ao gravar o histórico não pode custar a resposta ao usuário
    try:
        with Session(engine) as session, session.begin():
            log = save_question_log(
                session, state, llm_model=llm_model, duration_ms=duration_ms
            )
            return log.id
    except SQLAlchemyError:
        logger.exception("Falha ao gravar o log da pergunta %r", state.question)
        return None
