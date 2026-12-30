"""Gravar e ler o histórico de perguntas.

Rodam na sessão recebida: quem chama controla a transação.
"""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from ask_to_data.db.models import QuestionLog, Source
from ask_to_data.graph.state import GraphState


def save_question_log(
    session: Session, state: GraphState, *, llm_model: str, duration_ms: int
) -> QuestionLog:
    """Registra o estado final de uma pergunta."""
    # A fonte pode não existir (o próprio erro da pergunta, ou apagada no meio):
    # aí o log fica sem source_id, senão a chave estrangeira recusaria o INSERT
    source = session.get(Source, state.source_id)
    result = state.result
    log = QuestionLog(
        source_id=source.id if source else None,
        source_name=source.name if source else None,
        question=state.question,
        generated_sql=state.generated_sql,
        validated_sql=state.validated_sql,
        explanation=state.explanation,
        attempts=state.attempts,
        error_kind=state.error.kind if state.error else None,
        error_message=state.error.message if state.error else None,
        row_count=len(result.rows) if result else None,
        truncated=result.truncated if result else None,
        answer=state.answer,
        llm_model=llm_model,
        duration_ms=duration_ms,
    )
    session.add(log)
    session.flush()  # gera o id
    return log


def recent_questions(
    session: Session, *, source_id: int | None = None, limit: int = 20
) -> Sequence[QuestionLog]:
    """As últimas perguntas, da mais nova para a mais antiga."""
    query = select(QuestionLog).order_by(QuestionLog.created_at.desc()).limit(limit)
    if source_id is not None:
        query = query.where(QuestionLog.source_id == source_id)
    return session.scalars(query).all()
