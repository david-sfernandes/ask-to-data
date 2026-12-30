"""Modelo falso para rodar o grafo sem API (LLM_PROVIDER=offline).

Não entende a pergunta: gera SELECT * da primeira tabela do catálogo e uma
resposta fixa. Serve para testar a interface e o fluxo inteiro (validação,
execução, log) sem chave e sem custo.
"""

import re
from typing import Any

from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda

from ask_to_data.graph.types import AnswerOutput, SQLOutput

# O catálogo vai ao modelo como DDL: "CREATE TABLE schema.tabela ("
_FIRST_TABLE = re.compile(r"CREATE TABLE (\S+) \(")


class OfflineChatModel(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "offline"

    def _generate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        message = AIMessage("Modelo offline: sem resposta em texto livre.")
        return ChatResult(generations=[ChatGeneration(message=message)])

    def with_structured_output(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, schema: Any, **kwargs: Any
    ) -> Runnable[LanguageModelInput, Any]:
        if schema is SQLOutput:
            return RunnableLambda(_sql)
        if schema is AnswerOutput:
            return RunnableLambda(_answer)
        raise NotImplementedError(f"Modelo offline não gera {schema!r}")


def _text(messages: Any) -> str:
    return "\n".join(str(m.content) for m in messages)


def _sql(messages: Any) -> SQLOutput:
    match = _FIRST_TABLE.search(_text(messages))
    table = match.group(1) if match else "tabela_inexistente"
    return SQLOutput(
        sql=f"SELECT * FROM {table} LIMIT 20",
        explanation="Modelo offline: mostra as primeiras linhas da primeira tabela.",
    )


def _answer(_messages: Any) -> AnswerOutput:
    return AnswerOutput(
        answer="Modelo offline (LLM_PROVIDER=offline): a consulta rodou, veja a "
        "tabela. Para respostas de verdade, configure o Gemini no .env.",
    )
