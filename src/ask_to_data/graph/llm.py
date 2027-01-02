"""Fábrica do modelo de linguagem: o único módulo que sabe qual é o provedor.

Os nós recebem um BaseChatModel genérico e capturam LLM_ERRORS: trocar de
provedor mexe só aqui (create_llm e a tupla de exceções).
"""

import httpx
import openai
from google.genai.errors import APIError
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_google_genai.chat_models import ChatGoogleGenerativeAIError
from langchain_openai import ChatOpenAI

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
    openai.OpenAIError,  # OpenAI: cota, chave, rede, resposta cortada (base de todos)
    httpx.HTTPError,  # rede: timeout, conexão recusada
    OutputParserException,  # resposta fora do formato pedido (with_structured_output)
)


def create_llm(settings: Settings) -> BaseChatModel:
    """O modelo do provedor escolhido em LLM_PROVIDER.

    Levanta ValueError com a instrução quando falta chave ou modelo no .env.
    """
    match settings.llm_provider:
        case "offline":
            return OfflineChatModel()
        case "google":
            return _google(settings)
        case "openai":
            return _openai(settings)


def _google(settings: Settings) -> BaseChatModel:
    if settings.llm_api_key is None:
        raise ValueError("Defina LLM_API_KEY no .env com a chave da API do Gemini.")
    return ChatGoogleGenerativeAI(
        model=settings.model_name,
        api_key=settings.llm_api_key,
        temperature=0,  # SQL: a mesma pergunta deve gerar a mesma consulta
        # Sem timeout, uma chamada travada deixa a interface girando sem fim.
        # O padrão do cliente são 6 novas tentativas: minutos numa queda real.
        timeout=LLM_TIMEOUT_SECONDS,
        max_retries=LLM_MAX_RETRIES,
    )


def _openai(settings: Settings) -> BaseChatModel:
    if settings.llm_api_key is None:
        raise ValueError("Defina LLM_API_KEY no .env com a chave da API da OpenAI.")
    if settings.llm_model is None:
        raise ValueError(
            "Defina LLM_MODEL no .env com o modelo do OpenAI que quer usar. O "
            "modelo define o custo, por isso não há um padrão."
        )
    return ChatOpenAI(
        model=settings.llm_model,
        api_key=settings.llm_api_key,
        # Sem temperature: os modelos de raciocínio recusam qualquer valor
        # diferente do padrão (erro 400). A saída estruturada e o validador
        # seguram a consistência do SQL.
        timeout=LLM_TIMEOUT_SECONDS,
        max_retries=LLM_MAX_RETRIES,
    )
