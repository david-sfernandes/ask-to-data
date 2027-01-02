"""Escolha do provedor de LLM pelo .env (graph/llm.py). Sem chamadas de rede:
só constrói os clientes."""

from typing import Any

import httpx2
import openai
import pytest
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from ask_to_data.config import Settings
from ask_to_data.graph.llm import LLM_ERRORS, create_llm
from ask_to_data.graph.offline import OfflineChatModel


def _settings(**values: Any) -> Settings:
    # model_construct: sem ler o .env nem validar os campos do banco
    defaults: dict[str, Any] = {
        "llm_provider": "google",
        "llm_model": None,
        "llm_api_key": None,
    }
    return Settings.model_construct(**(defaults | values))


def test_gemini_usa_o_modelo_padrao():
    settings = _settings(llm_api_key=SecretStr("k"))

    llm = create_llm(settings)

    assert isinstance(llm, ChatGoogleGenerativeAI)
    assert settings.model_name == "gemini-3.8-flash"
    assert llm.model.endswith("gemini-3.8-flash")


def test_gemini_com_modelo_escolhido():
    settings = _settings(llm_api_key=SecretStr("k"), llm_model="gemini-outro")
    assert settings.model_label == "gemini-outro"


def test_gemini_sem_chave():
    with pytest.raises(ValueError, match="LLM_API_KEY"):
        create_llm(_settings())


def test_openai():
    settings = _settings(
        llm_provider="openai", llm_api_key=SecretStr("k"), llm_model="gpt-x"
    )

    llm = create_llm(settings)

    assert isinstance(llm, ChatOpenAI)
    assert llm.model_name == "gpt-x"
    # Sem temperature: modelos de raciocínio recusam valores fora do padrão
    assert llm.temperature is None


def test_openai_sem_chave():
    with pytest.raises(ValueError, match="LLM_API_KEY"):
        create_llm(_settings(llm_provider="openai", llm_model="gpt-x"))


def test_openai_exige_o_modelo():
    settings = _settings(llm_provider="openai", llm_api_key=SecretStr("k"))

    assert settings.model_name is None
    assert settings.model_label == "modelo não definido"
    with pytest.raises(ValueError, match="LLM_MODEL"):
        create_llm(settings)


def test_offline():
    settings = _settings(llm_provider="offline")
    assert isinstance(create_llm(settings), OfflineChatModel)
    assert settings.model_label == "offline"


def test_erros_do_openai_sao_tratados_como_falha_do_llm():
    # Os nós capturam LLM_ERRORS: um erro do OpenAI não pode virar exceção solta.
    # O SDK do OpenAI usa o httpx2 (não o httpx) e embrulha os erros de rede
    # em OpenAIError, que está na tupla
    request = httpx2.Request("POST", "https://api.openai.com/v1/responses")
    error = openai.APIConnectionError(request=request)
    assert isinstance(error, LLM_ERRORS)
