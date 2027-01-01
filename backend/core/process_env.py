"""What a child process needs from this one's environment to start at all, whatever else its allow-list keeps (F1533).

Windows will not start a program without some of its own variables: without SYSTEMROOT and the rest, Playwright's
Node driver exits at once ("Connection closed while reading from the driver"). An allow-list written for Linux and
macOS (PATH, HOME, LANG, TMPDIR) keeps none of them, and Synapse's browser never started on Windows, from 2.0.0 to
2.0.3 (BRW5). None of these names holds a secret: they say where the system, the person's folders and the temporary
folder are, and what the machine is. On Linux and macOS they are not set, so keeping them keeps nothing there.

Every env allow-list in backend/core takes them from here (tests/unit/test_every_child_env_keeps_what_windows_needs.py).

And what a program that isn't ours must not be given (F1911). A local MCP server is often a package fetched as it
starts, and a program may log its environment, print it in a crash or send it to its error reporting. This process
holds the key that signs sign-ins, the internal token and the database's address: with one of those, whoever reads
that log can act as this SynapseOrch. So everything outside is started with `without_own_secrets`, and an MCP server
with `for_outside_server`, which holds the model keys back too.
"""
from __future__ import annotations

import os
from collections.abc import Mapping

#: What Windows needs to start a process (BRW5's probe: the browser host started with exactly these added).
WINDOWS_START: frozenset[str] = frozenset({
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
    "PROGRAMDATA", "PROGRAMFILES", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "TEMP", "TMP",
})


def windows_start(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """`WINDOWS_START`'s names that are set in `environ` (this process's environment by default), with their values."""
    source = os.environ if environ is None else environ
    return {k: v for k, v in source.items() if k in WINDOWS_START}


#: This app's own secrets that don't carry its name: its databases, its queue, its file storage, its metrics.
_OWN_SECRETS: frozenset[str] = frozenset({
    "COCOINDEX_DATABASE_URL", "SCALE_POSTGRES_URL", "POSTGRES_PASSWORD", "REDIS_URL",
    "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY", "METRICS_TOKEN",
})
#: A `SYNAPSE_` name holding one of these words is a secret. By word, so a new one is held back the day it is added.
_SECRET_WORDS: frozenset[str] = frozenset({"TOKEN", "SECRET", "SECRETS", "KEY", "PASSWORD"})

#: What the model providers' keys are called in an environment, by the provider's own name for it.
MODEL_KEYS: frozenset[str] = frozenset({
    "OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY", "XAI_API_KEY", "GROK_API_KEY",
    "DEEPSEEK_API_KEY", "MOONSHOT_API_KEY", "MISTRAL_API_KEY", "NVIDIA_API_KEY", "OPENROUTER_API_KEY",
    "DASHSCOPE_API_KEY", "QWEN_API_KEY", "ZAI_API_KEY", "ZHIPUAI_API_KEY", "GROQ_API_KEY", "CEREBRAS_API_KEY",
    "TOGETHER_API_KEY", "FIREWORKS_API_KEY", "MINIMAX_API_KEY", "COHERE_API_KEY", "CO_API_KEY", "VOYAGE_API_KEY",
    "JINA_API_KEY", "HF_TOKEN", "HUGGINGFACE_TOKEN", "HUGGING_FACE_HUB_TOKEN", "HUGGINGFACEHUB_API_TOKEN",
    "AWS_BEARER_TOKEN_BEDROCK", "COPILOT_GITHUB_TOKEN",
})


def is_own_secret(name: str) -> bool:
    """Whether the variable `name` holds a secret of this app's own."""
    upper = name.upper()
    if upper in _OWN_SECRETS:
        return True
    return upper.startswith("SYNAPSE_") and (
        upper.endswith("_DB_URL") or bool(_SECRET_WORDS & set(upper.split("_"))))


def without_own_secrets(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """`environ` (this process's by default) less this app's own secrets: what any program that isn't ours is given."""
    source = os.environ if environ is None else environ
    return {k: v for k, v in source.items() if not is_own_secret(k)}


def for_outside_server(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """What a local MCP server is started with, before the variables set on its own card: `without_own_secrets`, less
    the model keys.

    Held back by name rather than cut to an allow-list: a proxy, a certificate, a PATH addition or a GITHUB_TOKEN set
    for the machine still reaches it, so a server that works today keeps working. One that calls a model of its own is
    given its key on its card, where a person chose to."""
    return {k: v for k, v in without_own_secrets(environ).items() if k.upper() not in MODEL_KEYS}
