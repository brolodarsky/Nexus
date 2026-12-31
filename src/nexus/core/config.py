import os
from pathlib import Path
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict
from dotenv import load_dotenv

env_path = Path(__file__).resolve().parent.parent.parent.parent / ".env"
load_dotenv(dotenv_path=env_path)
# Privacy-first default (`S5`): prevent LangChain SDK from implicitly shipping private Vault/email prompts
# to external LangSmith cloud servers unless `LANGCHAIN_TRACING_V2=true` is explicitly opted in.
os.environ.setdefault("LANGCHAIN_TRACING_V2", "false")


class EngineSettings(BaseSettings):
    # AI & Search
    openai_api_key: Optional[str] = None
    openai_model: str = "gpt-6-luna"
    # Default OpenAI model identifiers mapped symmetrically across all 4 capability tiers:
    # - `"low"` (`gpt-6-luna`): Ultra-fast, ultra-cheap classification, short edits, and subagents ($0.10/$0.50).
    # - `"medium"` (`gpt-5.6-terra`): Balanced everyday OpenAI model ($2.50/$10).
    # - `"strong"` (`gpt-5.6-sol`): Deep multi-step OpenAI reasoning ($5/$20).
    # - `"ultra"` (`gpt-6-astra`): Frontier OpenAI reasoning for deep architecture and long-horizon work ($10/$50, 2x >272K).
    openai_model_low: str = "gpt-6-luna"
    openai_model_medium: str = "gpt-5.6-terra"
    openai_model_strong: str = "gpt-5.6-sol"
    openai_model_ultra: str = "gpt-6-astra"
    # Gemini API credentials & provider routing:
    # - gemini_api_key / google_api_key: Optional API key from Google AI Studio (`GEMINI_API_KEY` or `GOOGLE_API_KEY` in `.env`)
    # - anthropic_api_key: Optional API key from Anthropic Console (`ANTHROPIC_API_KEY` in `.env`)
    # - ai_provider: `"auto"` (uses Gemini if a Gemini key is configured, else Anthropic if configured, else OpenAI), `"gemini"`, `"anthropic"`, or `"openai"`
    gemini_api_key: Optional[str] = None
    google_api_key: Optional[str] = None
    anthropic_api_key: Optional[str] = None
    ai_provider: str = "auto"
    # Default Gemini model identifiers mapped symmetrically across all 4 capability tiers:
    # - `"low"` (`gemini-3.5-flash-lite`): Fast, low-cost subagents, mobile queries, and lightweight extraction ($0.30/$2.50, flat 1M).
    # - `"medium"` (`gemini-helium`): Everyday interactive Commander default ($1.50/$7.50, flat 1M rate).
    # - `"strong"` (`gemini-4-neon`): Fast frontier reasoning reserved for explicit escalation or `1× Boost` turns ($3/$15, flat 1M).
    # - `"ultra"` (`gemini-4-carbon`): Maximum-depth frontier reasoning and deep verification loops ($4/$20, flat 1M).
    gemini_model_low: str = "gemini-3.5-flash-lite"
    gemini_model_medium: str = "gemini-helium"
    gemini_model_strong: str = "gemini-4-neon"
    gemini_model_ultra: str = "gemini-4-carbon"
    # Default Anthropic Claude model identifiers mapped across all 4 capability tiers
    # (`claude-fable-5-2` ultra, `claude-opus-5-5` strong, `claude-sonnet-5-5` medium, `claude-haiku-5-5` low)
    anthropic_model_low: str = "claude-haiku-5-5"
    anthropic_model_medium: str = "claude-sonnet-5-5"
    anthropic_model_strong: str = "claude-opus-5-5"
    anthropic_model_ultra: str = "claude-fable-5-2"
    # Default tier selection (`"ultralow"`, `"low"`, `"medium"`, `"strong"`, or `"ultra"`) for the parent NexusAgent vs. spawned subagents:
    # Primary Commander defaults to `"medium"` (`gemini-helium` / `claude-sonnet-5-5`), while subagents default to `"low"`.
    # `"ultralow"` (`nexus_model_ultralow`, default `claude-haiku-5-5`) resolves independently of the active parent provider
    # whenever its provider API key is configured, giving the Orchestrator an opt-in ~$0.10/$0.50 tier for high-volume email/web/tab summarization.
    nexus_primary_tier: str = "medium"
    nexus_subagent_tier: str = "low"
    nexus_model_ultralow: str = "claude-haiku-5-5"
    # Subagent Tier Clamp (`C3`): prevents Head Agent turns from fanning out expensive `"strong"` / `"ultra"` workers by default.
    # Override via `NEXUS_ALLOW_STRONG_SUBAGENTS=true` in `.env` when deep multi-worker Opus/Neon/Carbon/Fable synthesis is needed.
    nexus_allow_strong_subagents: bool = False
    # Per-Tier HTTP Request Timeouts & SDK Retries:
    # Splitting timeouts by tier gives `"strong"` / `"ultra"` reasoning models (`180s`, `1` retry) headroom over deep context
    # windows while making `"medium"`/`"low"` calls fail fast (`60s`, `2` retries) instead of stalling 20 minutes on hung sockets.
    # Optional `AI_REQUEST_TIMEOUT` / `AI_MAX_RETRIES` overrides in `.env` take precedence across all tiers when set.
    ai_timeout_strong: int = 180
    ai_max_retries_strong: int = 1
    ai_timeout_default: int = 60
    ai_max_retries_default: int = 2
    ai_request_timeout: Optional[int] = None
    ai_max_retries: Optional[int] = None
    ai_include_thoughts: bool = True
    anthropic_thinking_max_tokens: int = 16384
    # Wall-clock execution timeouts (seconds) preventing hung external sockets/APIs from freezing worker threads:
    # - nexus_tool_timeout: Maximum wait for a single non-subagent tool batch (e.g. fetch_emails, web_search, CLI tools).
    # - nexus_browser_task_timeout: Maximum total wall-clock budget for a multi-relay `run_browser_task` execution.
    # - nexus_subagent_timeout: Maximum total wall-clock budget for a single `spawn_subagent` worker loop.
    nexus_tool_timeout: int = 120
    nexus_browser_task_timeout: int = 360
    nexus_subagent_timeout: int = 900
    # Subagent ReAct loop circuit breakers (`spawn_subagent` in `src/nexus/agent/subagent.py`):
    # Both fields live on `EngineSettings` (`pydantic_settings.BaseSettings`) and can be overridden in `.env`
    # via `SUBAGENT_MAX_TURNS` and `SUBAGENT_MAX_UNCACHED_INPUT_TOKENS`.
    # - subagent_max_turns: Maximum tool-calling iterations before forcing a final synthesis turn (soft notice at max_turns - 2).
    # - subagent_max_uncached_input_tokens: Cumulative *uncached* input-token ceiling (`input_tokens - cached_tokens`) per
    #   subagent run so KV-cached turns and `context_files` pre-hydration are not penalized while context bloat and broken-cache
    #   spirals remain bounded (soft notice at 80%).
    subagent_max_turns: int = 25
    subagent_max_uncached_input_tokens: int = 450_000
    # Default read_file unbounded-read ceilings (`C5` — prevents single un-sliced reads of 50k–65k-char logs/transcripts
    # from flooding the active context window; overridden in `.env` via `NEXUS_READ_FILE_DEFAULT_MAX_LINES` / `..._MAX_CHARS`).
    nexus_read_file_default_max_lines: int = 250
    nexus_read_file_default_max_chars: int = 14_000
    # Hard character ceiling on explicit line-range reads (`start_line`/`end_line`) when `apply_default_cap=True`.
    # Prevents wide rows (e.g., 780-column `.xlsx` sheets rendered as Markdown tables) from bypassing the default
    # cap and dumping 100 KB+ into the active context window; overridden via `NEXUS_READ_FILE_EXPLICIT_MAX_CHARS`.
    nexus_read_file_explicit_max_chars: int = 24_000
    # MCP inline UTF-8 byte ceiling (`src/nexus/mcp/server.py` — external IDE harnesses like Antigravity replace
    # `call_mcp_tool` responses `>10 KiB` / `10,240 B` with a zero-preview `output.txt` stub; keeping MCP returns
    # `<= 9,500 B` preserves inline `cache://` handles, section landmarks, and top content while caching uncached
    # overflow under `cache://mcp/<tool>-<hash>` for lossless `read_file` line slicing; `<= 0` disables).
    nexus_mcp_max_inline_bytes: int = 9_500
    # Retention window (days) for pruning resolved `transactions`, `revisions`, and `hitl_outcomes` in `hitl.db`.
    # Pending transactions are never pruned; setting `<= 0` disables automatic retention pruning.
    nexus_hitl_retention_days: int = 90
    # Retention window (days) for pruning ephemeral local staging caches under `logs/`
    # (`email_attachments`, `browser_media`, `pdf_work`, `pdf_outputs`, `media_audio`, `tts_audio`, `gdrive_staging`;
    # `email_quarantine` defaults to 30d to match Gmail's Trash recovery window when using the default setting).
    # `logs/uploads/` is swept separately by read-only reference count against `chats.db` (leaving `chats.db` untouched).
    # Overridden in `.env` via `NEXUS_EPHEMERAL_CACHE_RETENTION_DAYS`; setting `<= 0` disables automatic pruning.
    nexus_ephemeral_cache_retention_days: int = 14
    # Periodic background GC sweep interval (hours) inside FastAPI's lifespan worker (`src/nexus/core/cache_gc.py`).
    # Runs ephemeral cache TTL pruning + read-only orphaned `logs/uploads/` GC for long-running server processes.
    # Overridden in `.env` via `NEXUS_CACHE_GC_INTERVAL_HOURS`; setting `<= 0` disables the periodic timer (startup GC still runs).
    nexus_cache_gc_interval_hours: int = 24
    # Two-layer private `Vault/.git` auto-sync (`src/nexus/core/vault_sync.py`):
    # - nexus_vault_autosync_enabled: Master switch for FastAPI's debounced HITL + periodic background sync worker.
    # - nexus_vault_autosync_debounce_seconds: Quiet-period delay batching rapid HITL approvals/rollbacks into one commit.
    # - nexus_vault_autosync_interval_minutes: Periodic sweep cadence catching direct Obsidian edits (<= 0 disables sweep).
    nexus_vault_autosync_enabled: bool = True
    nexus_vault_autosync_debounce_seconds: int = 60
    nexus_vault_autosync_interval_minutes: int = 30
    # GUI Cloud Text-to-Speech (OpenAI Audio Speech API — `src/nexus/core/tts.py`, `/api/tts/*`):
    # - nexus_tts_model: Default synthesis model (`NEXUS_TTS_MODEL` in `.env`; supports `gpt-4o-mini-tts`, `tts-1`, `tts-1-hd`).
    # - nexus_tts_voice: Default voice preset (`NEXUS_TTS_VOICE` in `.env`; e.g. `coral`, `sage`, `alloy`).
    nexus_tts_model: str = "gpt-4o-mini-tts"
    nexus_tts_voice: str = "coral"
    tavily_api_key: Optional[str] = None
    
    # Gmail: auth lives in .secrets/token_gmail*.json (see shared_tools/gmail_engine.py); supports multiple accounts.

    # Control Panel API Security (`S6` — `src/nexus/api/security.py`):
    # - nexus_api_token: Optional static Bearer/X-Nexus-Token override (`NEXUS_API_TOKEN` in `.env`).
    #   When empty, `get_or_create_api_token()` generates and persists a 32-byte URL-safe secret in `.secrets/api_token`.
    # - nexus_localhost_only: When `True` (`NEXUS_LOCALHOST_ONLY=true`), rejects non-loopback `Host` headers and remote LAN/Tailscale peers.
    nexus_api_token: str = ""
    nexus_localhost_only: bool = False

    # Telegram Mobile Voice & Notification Bridge (`src/nexus/shared_tools/telegram_bridge.py`):
    # - telegram_bot_token: Optional Bot API token from @BotFather (`TELEGRAM_BOT_TOKEN` in `.env`).
    # - telegram_allowed_user_id: Optional numeric Telegram User ID (`TELEGRAM_ALLOWED_USER_ID` in `.env`) authorized to invoke
    #   NexusAgent. If omitted on first launch, the bridge automatically enrolls and locks onto the first user who messages the bot.
    # - telegram_default_tier: Default capability tier (`"low"`, `"medium"`, or `"strong"`) used for mobile turns unless overridden via `/fast` or `/strong`. Defaults to `"low"` for fast sub-second mobile turns.
    # - telegram_enabled: Master toggle (`True` by default) controlling automatic background long-polling during FastAPI startup.
    telegram_bot_token: Optional[str] = None
    telegram_allowed_user_id: Optional[str] = None
    telegram_default_tier: str = "low"
    telegram_enabled: bool = True

    # LangSmith Tracing (opt-in only; local SQLite telemetry in `logs/chats.db` supersedes external prompt shipping)
    langchain_tracing_v2: str = "false"
    langchain_project: Optional[str] = None
    langchain_api_key: Optional[str] = None

    # Pydantic V2 settings config (`SettingsConfigDict` replaces deprecated inner `class Config:`).
    model_config = SettingsConfigDict(env_file=str(env_path), extra="ignore")

settings = EngineSettings()

# Module-level guard ensuring the LangSmith privacy warning logs at most once per process startup
_langsmith_warned = False


def is_langsmith_tracing_enabled() -> bool:
    """Return True only when external LangSmith tracing (`LANGCHAIN_TRACING_V2`) is explicitly enabled."""
    raw = os.environ.get("LANGCHAIN_TRACING_V2")
    if raw is None:
        raw = EngineSettings().langchain_tracing_v2
    return str(raw or "").strip().lower() in ("true", "1", "yes")


def warn_if_langsmith_enabled() -> bool:
    """Emit a prominent one-time startup privacy warning if external LangSmith cloud tracing is active."""
    global _langsmith_warned
    if not is_langsmith_tracing_enabled():
        return False
    if not _langsmith_warned:
        _langsmith_warned = True
        from nexus.core.logger import logger

        logger.warning(
            "PRIVACY WARNING: LANGCHAIN_TRACING_V2 is enabled — full prompts, Vault notes, health/financial records, "
            "and email payloads are being sent to external LangSmith servers. Set LANGCHAIN_TRACING_V2=false in .env "
            "unless actively debugging."
        )
    return True
