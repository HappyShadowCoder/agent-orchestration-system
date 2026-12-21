from langchain_anthropic import ChatAnthropic
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import ChatOpenAI, OpenAIEmbeddings

from app.config import ProviderName
from app.runtime_settings import get_effective_settings


def build_chat_model(
    provider: ProviderName,
    model: str,
    temperature: float = 0.0,
) -> BaseChatModel:
    """Instantiate a LangChain chat model using live effective settings (DB overrides + .env)."""
    settings = get_effective_settings()

    if provider == "openai":
        return ChatOpenAI(
            model=model,
            temperature=temperature,
            api_key=settings.openai_api_key,
        )

    if provider == "anthropic":
        return ChatAnthropic(
            model=model,
            temperature=temperature,
            api_key=settings.anthropic_api_key,
        )

    raise ValueError(f"Unsupported LLM provider: {provider}")


def _attach_fallback(
    primary: BaseChatModel,
    primary_provider: ProviderName,
    primary_model: str,
) -> BaseChatModel:
    """Attach the configured fallback model if it is different and has a valid key."""
    settings = get_effective_settings()
    is_same = (
        settings.fallback_provider == primary_provider
        and settings.fallback_model == primary_model
    )
    if is_same or not settings.is_provider_configured(settings.fallback_provider):
        return primary

    fallback = build_chat_model(settings.fallback_provider, settings.fallback_model)
    return primary.with_fallbacks([fallback])


def get_supervisor_llm() -> BaseChatModel:
    """Return the LLM used by the Supervisor for routing, planning, and HITL decisions."""
    settings = get_effective_settings()
    primary = build_chat_model(settings.supervisor_provider, settings.supervisor_model)
    return _attach_fallback(primary, settings.supervisor_provider, settings.supervisor_model)


def get_worker_llm() -> BaseChatModel:
    """Return the LLM used by specialized workers (Security, Style, Test-Runner)."""
    settings = get_effective_settings()
    primary = build_chat_model(settings.worker_provider, settings.worker_model)
    return _attach_fallback(primary, settings.worker_provider, settings.worker_model)


def get_embeddings() -> OpenAIEmbeddings:
    """Return the embedding model used to vectorize coding guidelines in ChromaDB."""
    settings = get_effective_settings()
    return OpenAIEmbeddings(
        model=settings.embedding_model,
        api_key=settings.openai_api_key,
    )
