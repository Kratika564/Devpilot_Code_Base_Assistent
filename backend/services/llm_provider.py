from abc import ABC, abstractmethod
from collections.abc import Iterator
import json
import os
from typing import Any, NoReturn

import httpx
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    OpenAI,
    RateLimitError,
)

import database  # noqa: F401 - ensures environment variables are loaded


def _parse_model_list(raw: str, fallback: list[str]) -> list[str]:
    models = [item.strip() for item in raw.split(",") if item.strip()]
    return models or fallback


OPENAI_CHAT_MODELS: list[str] = _parse_model_list(
    os.getenv("OPENAI_CHAT_MODELS", "gpt-4o-mini,gpt-4o"),
    ["gpt-4o-mini", "gpt-4o"],
)
DEFAULT_OPENAI_MODEL = os.getenv("DEFAULT_OPENAI_MODEL", OPENAI_CHAT_MODELS[0]).strip()

GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
GEMINI_CHAT_MODELS: list[str] = _parse_model_list(
    os.getenv("GEMINI_CHAT_MODELS", "gemini-2.5-flash,gemini-2.5-pro"),
    ["gemini-2.5-flash", "gemini-2.5-pro"],
)
DEFAULT_GEMINI_MODEL = os.getenv("DEFAULT_GEMINI_MODEL", GEMINI_CHAT_MODELS[0]).strip()

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
OLLAMA_CHAT_MODELS: list[str] = _parse_model_list(
    os.getenv("OLLAMA_CHAT_MODELS", "qwen2.5-coder:3b,llama3.2:latest"),
    ["qwen2.5-coder:3b", "llama3.2:latest"],
)
DEFAULT_OLLAMA_MODEL = os.getenv("DEFAULT_OLLAMA_MODEL", OLLAMA_CHAT_MODELS[0]).strip()

LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", "60"))
if LLM_TIMEOUT_SECONDS <= 0:
    raise RuntimeError("LLM_TIMEOUT_SECONDS must be positive")


class LLMProviderError(RuntimeError):
    """Base error for LLM provider failures."""


class LLMConfigurationError(LLMProviderError):
    """Raised when provider credentials or configuration are missing."""


class LLMRateLimitError(LLMProviderError):
    """Raised when an LLM provider rate limit or quota is exceeded."""


class LLMModelNotAvailableError(ValueError):
    """Raised when the requested model is invalid or unavailable for the provider."""


class LLMProvider(ABC):
    """Clean provider interface for generating chat completions."""

    name: str

    @abstractmethod
    def available_models(self) -> list[str]:
        """Return configured or locally available model names for this provider."""

    @abstractmethod
    def default_model(self) -> str:
        """Return the default model name for this provider."""

    @abstractmethod
    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        model: str,
    ) -> str:
        """Generate an assistant reply from system prompt and chat messages."""

    @abstractmethod
    def stream_generate(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        model: str,
    ) -> Iterator[str]:
        """Stream generated assistant reply chunks incrementally."""


class OpenAIProvider(LLMProvider):
    """LLM provider backed by OpenAI or Gemini's OpenAI-compatible Chat Completions API."""

    def __init__(self, client: Any = None, force_gemini: bool = False):
        self._client = client
        self._force_gemini = force_gemini

    @property
    def name(self) -> str:
        return "gemini" if self._using_gemini() else "openai"

    def _using_gemini(self) -> bool:
        if self._force_gemini:
            return True
        return (
            self._client is None
            and not os.getenv("OPENAI_API_KEY", "").strip()
            and bool(os.getenv("GEMINI_API_KEY", "").strip())
        )

    def available_models(self) -> list[str]:
        if self._using_gemini():
            return list(GEMINI_CHAT_MODELS)
        return list(OPENAI_CHAT_MODELS)

    def default_model(self) -> str:
        if self._using_gemini():
            return DEFAULT_GEMINI_MODEL
        return DEFAULT_OPENAI_MODEL

    def _get_client(self) -> OpenAI:
        if self._client is not None:
            return self._client
        if self._using_gemini():
            gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
            if not gemini_key:
                raise LLMConfigurationError("GEMINI_API_KEY environment variable is not set")
            base_url = os.getenv("OPENAI_BASE_URL", "").strip() or GEMINI_OPENAI_BASE_URL
            self._client = OpenAI(
                api_key=gemini_key,
                base_url=base_url,
                timeout=LLM_TIMEOUT_SECONDS,
                max_retries=1,
            )
            return self._client

        openai_key = os.getenv("OPENAI_API_KEY", "").strip()
        if openai_key:
            base_url = os.getenv("OPENAI_BASE_URL", "").strip() or None
            self._client = OpenAI(
                api_key=openai_key,
                base_url=base_url,
                timeout=LLM_TIMEOUT_SECONDS,
                max_retries=1,
            )
            return self._client

        raise LLMConfigurationError(
            "OPENAI_API_KEY or GEMINI_API_KEY environment variable is not set"
        )

    def _prepare_request(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        model: str,
    ) -> tuple[Any, list[dict[str, str]]]:
        allowed = self.available_models()
        if model not in allowed:
            raise LLMModelNotAvailableError(
                f"Model '{model}' is not configured for OpenAI. Allowed models: {', '.join(allowed)}"
            )
        client = self._get_client()
        payload_messages = [{"role": "system", "content": system_prompt}, *messages]
        return client, payload_messages

    def _handle_exception(self, exc: Exception) -> NoReturn:
        if isinstance(exc, LLMProviderError):
            raise exc
        if isinstance(exc, RateLimitError):
            raise LLMRateLimitError(
                "OpenAI rate limit or quota exceeded. Please check billing or try again later."
            ) from exc
        if isinstance(exc, (APITimeoutError, APIConnectionError)):
            raise LLMProviderError(
                "OpenAI chat completion request timed out or could not connect"
            ) from exc
        if isinstance(exc, APIStatusError):
            raise LLMProviderError(
                f"OpenAI chat API returned status {exc.status_code}"
            ) from exc
        raise LLMProviderError("Unexpected error calling OpenAI chat API") from exc

    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        model: str,
    ) -> str:
        client, payload_messages = self._prepare_request(system_prompt, messages, model)
        try:
            response = client.chat.completions.create(
                model=model,
                messages=payload_messages,
                temperature=0.1,
            )
            content = response.choices[0].message.content if response.choices else None
            if not content or not content.strip():
                raise LLMProviderError("OpenAI returned an empty response")
            return content.strip()
        except Exception as exc:
            self._handle_exception(exc)

    def stream_generate(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        model: str,
    ) -> Iterator[str]:
        client, payload_messages = self._prepare_request(system_prompt, messages, model)
        stream = None
        yielded_any = False
        try:
            stream = client.chat.completions.create(
                model=model,
                messages=payload_messages,
                temperature=0.1,
                stream=True,
            )
            for event in stream:
                choices = getattr(event, "choices", None)
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                content = getattr(delta, "content", None) if delta is not None else None
                if isinstance(content, str) and content:
                    yielded_any = True
                    yield content
            if not yielded_any:
                raise LLMProviderError("OpenAI returned an empty streamed response")
        except Exception as exc:
            self._handle_exception(exc)
        finally:
            if stream is not None and hasattr(stream, "close"):
                stream.close()


class OllamaProvider(LLMProvider):
    """LLM provider backed by a local Ollama HTTP server."""

    name = "ollama"

    def __init__(
        self,
        base_url: str = OLLAMA_BASE_URL,
        http_client: httpx.Client | None = None,
    ):
        self._base_url = base_url.rstrip("/")
        self._http_client = http_client

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        if self._http_client is not None:
            return self._http_client.request(method, f"{self._base_url}{path}", **kwargs)
        with httpx.Client(timeout=LLM_TIMEOUT_SECONDS) as client:
            return client.request(method, f"{self._base_url}{path}", **kwargs)

    def available_models(self) -> list[str]:
        try:
            resp = self._request("GET", "/api/tags")
            resp.raise_for_status()
            data = resp.json()
            models = [
                str(item["name"]).strip()
                for item in data.get("models", [])
                if isinstance(item, dict) and item.get("name")
            ]
            if models:
                return models
        except Exception:
            pass
        return list(OLLAMA_CHAT_MODELS)

    def default_model(self) -> str:
        installed = self.available_models()
        if DEFAULT_OLLAMA_MODEL in installed:
            return DEFAULT_OLLAMA_MODEL
        return installed[0]

    def _prepare_payload(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        model: str,
        stream: bool,
    ) -> dict[str, Any]:
        installed = self.available_models()
        if model not in installed:
            raise LLMModelNotAvailableError(
                f"Model '{model}' is not available in Ollama. Available models: {', '.join(installed)}"
            )
        return {
            "model": model,
            "messages": [{"role": "system", "content": system_prompt}, *messages],
            "stream": stream,
            "options": {"temperature": 0.1},
        }

    def _handle_exception(self, exc: Exception) -> NoReturn:
        if isinstance(exc, LLMProviderError):
            raise exc
        if isinstance(exc, httpx.TimeoutException):
            raise LLMProviderError("Ollama request timed out") from exc
        if isinstance(exc, httpx.ConnectError):
            raise LLMProviderError(
                "Could not connect to Ollama server. Ensure Ollama is running."
            ) from exc
        if isinstance(exc, httpx.HTTPStatusError):
            raise LLMProviderError(
                f"Ollama API returned status {exc.response.status_code}"
            ) from exc
        raise LLMProviderError("Unexpected error calling Ollama API") from exc

    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        model: str,
    ) -> str:
        payload = self._prepare_payload(system_prompt, messages, model, stream=False)
        try:
            resp = self._request("POST", "/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
            message = data.get("message") or {}
            content = message.get("content")
            if not isinstance(content, str) or not content.strip():
                raise LLMProviderError("Ollama returned an empty response")
            return content.strip()
        except Exception as exc:
            self._handle_exception(exc)

    def stream_generate(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        model: str,
    ) -> Iterator[str]:
        payload = self._prepare_payload(system_prompt, messages, model, stream=True)
        client: httpx.Client | None = None
        yielded_any = False
        try:
            active_client = self._http_client
            if active_client is None:
                client = httpx.Client(timeout=LLM_TIMEOUT_SECONDS)
                active_client = client

            with active_client.stream(
                "POST", f"{self._base_url}/api/chat", json=payload
            ) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line:
                        continue
                    data = json.loads(line)
                    if data.get("error"):
                        raise LLMProviderError(str(data["error"]))
                    message = data.get("message") or {}
                    content = message.get("content")
                    if isinstance(content, str) and content:
                        yielded_any = True
                        yield content
                    if data.get("done"):
                        break

            if not yielded_any:
                raise LLMProviderError("Ollama returned an empty streamed response")
        except Exception as exc:
            self._handle_exception(exc)
        finally:
            if client is not None:
                client.close()


def default_provider_name() -> str:
    """Return 'gemini' when only GEMINI_API_KEY is configured, otherwise 'openai'."""
    if not os.getenv("OPENAI_API_KEY", "").strip() and os.getenv("GEMINI_API_KEY", "").strip():
        return "gemini"
    return "openai"


def get_llm_provider(provider_name: str) -> LLMProvider:
    """Instantiate the requested LLM provider ('openai', 'gemini', or 'ollama')."""
    normalized = provider_name.strip().lower()
    if normalized == "openai":
        return OpenAIProvider()
    if normalized == "gemini":
        return OpenAIProvider(force_gemini=True)
    if normalized == "ollama":
        return OllamaProvider()
    raise ValueError(
        f"Unsupported LLM provider '{provider_name}'. Supported providers: openai, gemini, ollama"
    )


def resolve_provider_and_model(
    provider_name: str | None = None,
    model: str | None = None,
    provider_override: LLMProvider | None = None,
) -> tuple[LLMProvider, str]:
    """Resolve and validate the selected provider and model name."""
    chosen_model = model.strip() if model and model.strip() else None
    if provider_override is not None:
        provider = provider_override
    else:
        if provider_name and provider_name.strip():
            resolved_name = provider_name
        elif chosen_model and chosen_model in GEMINI_CHAT_MODELS:
            resolved_name = "gemini"
        else:
            resolved_name = default_provider_name()
        provider = get_llm_provider(resolved_name)

    final_model = chosen_model or provider.default_model()
    allowed = provider.available_models()
    if final_model not in allowed:
        raise LLMModelNotAvailableError(
            f"Model '{final_model}' is not available for provider '{provider.name}'. Available: {', '.join(allowed)}"
        )
    return provider, final_model
