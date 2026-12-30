from langchain_core.language_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI

from ask_to_data.config import Settings


def create_llm(settings: Settings) -> BaseChatModel:
    if settings.google_api_key is None:
        raise ValueError("Defina GOOGLE_API_KEY no .env para usar o LLM.")

    return ChatGoogleGenerativeAI(
        model=settings.llm_model, api_key=settings.google_api_key, temperature=0
    )
