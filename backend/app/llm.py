"""Which language model the explainer and the question feature use.

Detection never touches this module. It only decides who writes the words:

- ``gemini`` — Google Gemini, through its OpenAI-compatible endpoint. Needs
  ``GEMINI_API_KEY``. Has a free tier, which makes it the default for the
  hosted demo.
- ``ollama`` — a local model through Ollama's OpenAI-compatible endpoint. Needs
  nothing but a running Ollama; meant for development on your own machine.
- ``none`` — no model. The explainer uses its deterministic fallback and
  questions report that no model is configured.

``LLM_PROVIDER`` picks one. Left unset, Gemini is used when ``GEMINI_API_KEY``
is set; Ollama is only used when chosen explicitly, because a hosted backend has
no Ollama to reach. The model for each provider comes from
``backend/config/models.json``; ``LLM_MODEL`` overrides it.

Gemini and Ollama share one code path: both speak the OpenAI chat-completions
format, so the same client with a different base URL serves either.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, TYPE_CHECKING, Literal, Optional

try:  # Optional at runtime: detection and the fallback never need it.
    import openai
except ImportError:  # pragma: no cover
    openai = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from openai import OpenAI

Provider = Literal["gemini", "ollama", "none"]

_PROVIDERS: tuple[Provider, ...] = ("gemini", "ollama", "none")

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
OLLAMA_BASE_URL_DEFAULT = "http://localhost:11434/v1"

# The model per provider lives in ``backend/config/models.json``, so switching
# models is a config change, not a code change; ``LLM_MODEL`` overrides it.
MODELS_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "models.json"


def load_default_models(path: Path = MODELS_CONFIG_PATH) -> dict[str, str]:
    """Provider → model name from the config file. A missing or unreadable file
    leaves no defaults (then only ``LLM_MODEL`` names a model), and says so."""
    try:
        models = json.loads(path.read_text(encoding="utf-8"))["models"]
        return {str(k): str(v).strip() for k, v in models.items() if str(v).strip()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        logging.getLogger("uvicorn.error").error("Could not read model config %s; set LLM_MODEL.", path)
        return {}


DEFAULT_MODELS: dict[str, str] = load_default_models()


def load_retired_models(path: Path = MODELS_CONFIG_PATH) -> dict[str, str]:
    """Model id -> why it must not be measured (for example, the API now routes it
    to a different model, so replies would carry the wrong label)."""
    try:
        return {str(k): str(v) for k, v in json.loads(path.read_text(encoding="utf-8")).get("retired", {}).items()}
    except (OSError, ValueError, AttributeError):
        return {}


def served_model(response: Any) -> Optional[str]:
    """The model the API says produced ``response``, without a ``models/`` prefix."""
    name = getattr(response, "model", None)
    if not isinstance(name, str) or not name.strip():
        return None
    name = name.strip()
    return name[len("models/"):] if name.startswith("models/") else name


class ServedModelMismatch(RuntimeError):
    """A cached reply was produced by a different model than the one requested
    (or the served model was not recorded), so its results would be mislabeled."""


def check_served(rows: Any, requested: str, where: str) -> None:
    """Raise ``ServedModelMismatch`` if any of ``rows`` (cached replies for
    ``requested``) has no served model or a different one."""
    bad = [r for r in rows if r.get("served_model") != requested]
    if bad:
        seen = sorted({str(r.get("served_model")) for r in bad})
        raise ServedModelMismatch(
            f"{where}: {len(bad)} cached repl{'y' if len(bad) == 1 else 'ies'} requested from {requested} "
            f"were served by {', '.join(seen)} ('None' means not recorded). These results would be mislabeled: "
            "remove those rows from the cache or measure the model that served them."
        )

DISPLAY_NAMES: dict[str, str] = {
    "gemini": "Gemini",
    "ollama": "the local model",
    "none": "a language model",
}


def provider() -> Provider:
    """The configured provider, resolved from the environment on every call."""
    chosen = os.environ.get("LLM_PROVIDER", "").strip().lower()
    if chosen in _PROVIDERS:
        return chosen  # type: ignore[return-value]
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    return "none"


def is_configured() -> bool:
    """Whether the chosen provider has what it needs to be called."""
    chosen = provider()
    if chosen == "gemini":
        return bool(os.environ.get("GEMINI_API_KEY")) and openai is not None
    if chosen == "ollama":
        return openai is not None
    return False


def display_name() -> str:
    return DISPLAY_NAMES[provider()]


def model_name() -> str:
    """The model to call: ``LLM_MODEL`` when set, else the provider's default."""
    override = os.environ.get("LLM_MODEL", "").strip()
    if override:
        return override
    return DEFAULT_MODELS.get(provider(), "")


_OPENAI_CLIENTS: dict[str, "OpenAI"] = {}

# Outbound limits for every model call. One call waits at most CALL_TIMEOUT
# seconds and is retried at most MAX_RETRIES times (the SDK's default is 2). A
# whole answer, which can take several calls, ends by ANSWER_DEADLINE seconds:
# ``bounded`` gives each call only the time the answer has left.
CALL_TIMEOUT = 60.0
MAX_RETRIES = 1
ANSWER_DEADLINE = 90.0


class Deadline:
    """The time one answer has left. ``clock`` is injectable for tests."""

    def __init__(self, seconds: float = ANSWER_DEADLINE, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._end = clock() + seconds

    def remaining(self) -> float:
        return max(0.0, self._end - self._clock())

    def expired(self) -> bool:
        return self.remaining() <= 0.0


def bounded(client: Any, deadline: Deadline) -> Any:
    """``client`` limited to what ``deadline`` has left: each attempt gets the
    remaining time divided across its attempts, capped at CALL_TIMEOUT, so the
    call and its retry together never outlast the answer. Clients without
    ``with_options`` (test doubles, the replay cache) are returned unchanged; the
    request body is never altered, so replay caches still match."""
    with_options = getattr(client, "with_options", None)
    if with_options is None:
        return client
    per_attempt = min(CALL_TIMEOUT, deadline.remaining() / (MAX_RETRIES + 1))
    return with_options(timeout=max(1.0, per_attempt), max_retries=MAX_RETRIES)


def openai_client() -> Optional["OpenAI"]:
    """A client for the configured provider, or ``None`` when unusable."""
    chosen = provider()
    if openai is None or chosen not in ("gemini", "ollama"):
        return None
    if chosen == "gemini":
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            return None
        base_url = GEMINI_BASE_URL
    else:
        key = "ollama"  # Ollama ignores the key, but the SDK requires one.
        base_url = os.environ.get("OLLAMA_BASE_URL", OLLAMA_BASE_URL_DEFAULT)
    cache_key = f"{chosen}:{base_url}"
    if cache_key not in _OPENAI_CLIENTS:
        _OPENAI_CLIENTS[cache_key] = openai.OpenAI(
            api_key=key, base_url=base_url, timeout=CALL_TIMEOUT, max_retries=MAX_RETRIES
        )
    return _OPENAI_CLIENTS[cache_key]
