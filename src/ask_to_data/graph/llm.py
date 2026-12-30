"""Fábrica do modelo de linguagem: o único módulo que sabe qual é o provedor.

Os nós recebem um BaseChatModel genérico e capturam LLM_ERRORS: trocar de
provedor mexe só aqui (create_llm e a tupla de exceções).
"""

import httpx
from google.genai.errors import APIError
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_google_genai.chat_models import ChatGoogleGenerativeAIError

from ask_to_data.config import Settings
from ask_to_data.graph.offline import OfflineChatModel

LLM_TIMEOUT_SECONDS = 60
LLM_MAX_RETRIES = 2

# Falhas de chamar o modelo (cota, chave inválida, rede, resposta recusada).
# Lista explícita em vez de Exception: um bug no nosso código não deve virar
# "não foi possível falar com o modelo".
LLM_ERRORS: tuple[type[Exception], ...] = (
    ChatGoogleGenerativeAIError,  # erros que o LangChain traduz do Gemini
    APIError,  # erros da API do Google que chegam sem tradução
    httpx.HTTPError,  # rede: timeout, conexão recusada
    OutputParserException,  # resposta fora do formato pedido (with_structured_output)
)


def create_llm(settings: Settings) -> BaseChatModel:
    if settings.llm_provider == "offline":
        return OfflineChatModel()
    if settings.google_api_key is None:
        raise ValueError("Defina GOOGLE_API_KEY no .env para usar o LLM.")

    return ChatGoogleGenerativeAI(
        model=settings.llm_model,
        api_key=settings.google_api_key,
        temperature=0,  # SQL: a mesma pergunta deve gerar a mesma consulta
        # Sem timeout, uma chamada travada deixa a interface girando sem fim.
        # O padrão do cliente são 6 novas tentativas: minutos numa queda real.
        timeout=LLM_TIMEOUT_SECONDS,
        max_retries=LLM_MAX_RETRIES,
    )
