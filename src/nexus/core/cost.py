"""
cost.py — Real-time LLM inference pricing catalog and cost estimation engine.

Provides pricing lookup tables for supported Google Gemini and OpenAI model families,
taking into account:
1. Standard uncached input prompt tokens ($ / 1M tokens)
2. Prompt context caching discounts ($ / 1M tokens, e.g. 75% Gemini discount or 50% OpenAI discount)
3. Output / completion tokens ($ / 1M tokens)
"""

# date, datetime, timezone: Used for date-aware pricing schedule transitions (e.g., Dec 1 Argon cutover)
from datetime import date, datetime, timezone
# Dict, Optional, Any: Type hints for pricing dictionary mapping and nullable parameters
from typing import Any, Dict, Optional


# ── Model Pricing Catalog (USD per 1,000,000 tokens) ─────────────────────────
# Pricing rates are expressed in dollars per 1M tokens ($ / 1,000,000).
# - "input": Standard prompt tokens evaluated without cache hit
# - "cached": Cached prompt tokens (Google Gemini context cache or OpenAI prompt cache)
# - "output": Generated candidate/completion tokens

# Context threshold (128k tokens) above which frontier Pro / Argon models scale to 2x pricing tier
# Google AI Studio and Gemini API double prompt and output rates when the prompt context window exceeds 128k tokens.
CONTEXT_STEPUP_THRESHOLD: int = 128_000
CONTEXT_STEPUP_MULTIPLIER: float = 2.0

# Context threshold (100k tokens) above which Claude Haiku 5.5 steps up 5x ($0.10/$0.01/$0.50 -> $0.50/$0.05/$2.50)
HAIKU_CONTEXT_STEPUP_THRESHOLD: int = 100_000
HAIKU_CONTEXT_STEPUP_MULTIPLIER: float = 5.0

# Context threshold (272k input tokens) above which OpenAI GPT-6 Astra steps up to long-context pricing ($20/$2/$75)
ASTRA_CONTEXT_STEPUP_THRESHOLD: int = 272_000
ASTRA_LONG_CONTEXT_PRICING: Dict[str, float] = {
    "input": 20.00,     # $20.00 / 1M prompt tokens (> 272k input tokens)
    "cached": 2.00,     # $2.00 / 1M cached tokens
    "output": 75.00,    # $75.00 / 1M completion & reasoning tokens
}

# Scheduled promotional rate cutover for legacy Gemini 3.8 Flash (effective 2027-01-01)
FLASH_38_PROMO_END_DATE: date = date(2027, 1, 1)
FLASH_38_PROMO_PRICING: Dict[str, float] = {
    "input": 0.75,      # $0.75 / 1M prompt tokens (introductory rate through 2026-12-31)
    "cached": 0.075,    # $0.075 / 1M cached tokens (90% discount)
    "output": 3.75,     # $3.75 / 1M completion & thinking tokens
}
FLASH_38_STANDARD_PRICING: Dict[str, float] = {
    "input": 1.50,      # $1.50 / 1M prompt tokens (standard rate starting 2027-01-01)
    "cached": 0.15,     # $0.15 / 1M cached tokens (90% discount)
    "output": 7.50,     # $7.50 / 1M completion & thinking tokens
}

# Scheduled promotional rate cutover for Gemini 4 Argon (effective 2026-12-01 local/UTC boundary)
ARGON_PROMO_END_DATE: date = date(2026, 12, 1)
ARGON_PROMO_PRICING: Dict[str, float] = {
    "input": 2.00,      # $2.00 / 1M prompt tokens (promo rate through 2026-11-30)
    "cached": 0.10,     # $0.10 / 1M cached tokens (95% discount)
    "output": 10.00,    # $10.00 / 1M completion & thinking tokens
}
ARGON_STANDARD_PRICING: Dict[str, float] = {
    "input": 4.00,      # $4.00 / 1M prompt tokens (standard rate starting 2026-12-01)
    "cached": 0.20,     # $0.20 / 1M cached tokens (95% discount)
    "output": 20.00,    # $20.00 / 1M completion & thinking tokens
}

# Base pricing per 1M tokens (for context <= 128k tokens)
MODEL_PRICING: Dict[str, Dict[str, float]] = {
    # ── Google Gemini Family ──────────────────────────────────────────────────
    # Ultra Tier: Gemini 4 Carbon (flat rate across entire 1M unified context window)
    "gemini-4-carbon": {
        "input": 4.00,      # $4.00 / 1M prompt tokens
        "cached": 0.20,     # $0.20 / 1M cached tokens (95% implicit caching discount)
        "output": 20.00,    # $20.00 / 1M completion & reasoning tokens
    },
    # Balanced / High-Efficiency Workhorse Tier: Gemini Helium (flat rate across entire 1M unified context window)
    "gemini-helium": {
        "input": 1.50,      # $1.50 / 1M prompt tokens
        "cached": 0.075,    # $0.075 / 1M cached tokens (95% implicit caching discount)
        "output": 7.50,     # $7.50 / 1M completion & reasoning tokens
    },
    # Alias for Gemini Helium (`models/gemini-4-helium` serves identical weights/rates)
    "gemini-4-helium": {
        "input": 1.50,
        "cached": 0.075,
        "output": 7.50,
    },
    # Legacy Balanced Workhorse Tier: Gemini 4 Hydrogen (retained for historical SQLite audit accuracy; flat 1M rate)
    "gemini-4-hydrogen": {
        "input": 1.50,      # $1.50 / 1M prompt tokens
        "cached": 0.075,    # $0.075 / 1M cached tokens (95% implicit caching discount)
        "output": 7.50,     # $7.50 / 1M completion & reasoning tokens
    },
    # Active Low-Latency Tier: Gemini 3.5 Flash-Lite (flat rate across 1M context)
    "gemini-3.5-flash-lite": {
        "input": 0.30,      # $0.30 / 1M prompt tokens
        "cached": 0.03,     # $0.03 / 1M cached tokens (90% implicit caching discount)
        "output": 2.50,     # $2.50 / 1M completion & reasoning tokens
    },
    # Legacy Low-Latency Tier: Gemini 3.8 Flash (retained for historical SQLite audit accuracy;
    # introductory rate through Dec 31, 2026; $1.50/$0.15/$7.50 starting Jan 1, 2027)
    "gemini-3.8-flash": {
        "input": 0.75,      # $0.75 / 1M prompt tokens (flat across 1M context)
        "cached": 0.075,    # $0.075 / 1M cached tokens (90% discount)
        "output": 3.75,     # $3.75 / 1M completion & thinking tokens
    },
    "gemini-2.5-flash": {
        "input": 0.075,
        "cached": 0.01875,
        "output": 0.30,
    },
    "gemini-1.5-flash": {
        "input": 0.075,
        "cached": 0.01875,
        "output": 0.30,
    },
    # Deep Reasoning / Strong Tier: Gemini 4 Neon (flat rate across entire 1M unified context window)
    "gemini-4-neon": {
        "input": 3.00,      # $3.00 / 1M prompt tokens
        "cached": 0.15,     # $0.15 / 1M cached tokens (95% implicit caching discount)
        "output": 15.00,    # $15.00 / 1M completion & thinking tokens
    },
    # Legacy Deep Reasoning / Strong Tier: Gemini 4 Argon (retained for historical audit accuracy;
    # promo rate through Nov 30, 2026; $4.00/$0.20/$20.00 starting Dec 1, 2026; flat 1M context)
    "gemini-4-argon": {
        "input": 2.00,      # $2.00 / 1M prompt tokens (flat across 1M context)
        "cached": 0.10,     # $0.10 / 1M cached tokens (95% discount)
        "output": 10.00,    # $10.00 / 1M completion & thinking tokens
    },
    "gemini-2.5-pro": {
        "input": 1.25,
        "cached": 0.3125,
        "output": 5.00,
    },
    "gemini-1.5-pro": {
        "input": 1.25,
        "cached": 0.3125,
        "output": 5.00,
    },

    # ── OpenAI Family ─────────────────────────────────────────────────────────
    # Active Low-Latency Tier: GPT-6 Luna
    "gpt-6-luna": {
        "input": 0.10,      # $0.10 / 1M prompt tokens
        "cached": 0.01,     # $0.01 / 1M cached tokens (90% discount)
        "output": 0.50,     # $0.50 / 1M completion tokens
    },
    # Legacy Fast / Low-Latency Tier: GPT Mini family (retained for historical audit accuracy)
    "gpt-5.4-mini": {
        "input": 0.15,      # $0.15 / 1M prompt tokens
        "cached": 0.075,    # $0.075 / 1M cached tokens (50% discount)
        "output": 0.60,     # $0.60 / 1M completion tokens
    },
    "gpt-4o-mini": {
        "input": 0.15,
        "cached": 0.075,
        "output": 0.60,
    },
    # Balanced Medium Tier: GPT Terra / 4o family
    "gpt-5.6-terra": {
        "input": 2.50,      # $2.50 / 1M prompt tokens
        "cached": 1.25,     # $1.25 / 1M cached tokens (50% discount)
        "output": 10.00,    # $10.00 / 1M completion tokens
    },
    "gpt-4o": {
        "input": 2.50,
        "cached": 1.25,
        "output": 10.00,
    },
    # Deep Reasoning / Strong Tier: GPT Sol / o-series family
    "gpt-5.6-sol": {
        "input": 5.00,      # $5.00 / 1M prompt tokens
        "cached": 2.50,     # $2.50 / 1M cached tokens
        "output": 20.00,    # $20.00 / 1M completion tokens
    },
    # Ultra Tier: GPT-6 Astra (<=272k input: $10/$1/$50; >272k input: $20/$2/$75) & GPT-6.2 Astra ($8/$0.40/$40)
    "gpt-6-astra": {
        "input": 10.00,     # $10.00 / 1M prompt tokens (<= 272k input tokens)
        "cached": 1.00,     # $1.00 / 1M cached tokens
        "output": 50.00,    # $50.00 / 1M completion tokens (<= 272k input tokens)
    },
    "gpt-6.2-astra": {
        "input": 8.00,      # $8.00 / 1M prompt tokens
        "cached": 0.40,     # $0.40 / 1M cached tokens (95% discount)
        "output": 40.00,    # $40.00 / 1M completion tokens
    },
    "o1": {
        "input": 15.00,
        "cached": 7.50,
        "output": 60.00,
    },
    "o3-mini": {
        "input": 1.10,
        "cached": 0.55,
        "output": 4.40,
    },

    # ── Anthropic Claude Family ───────────────────────────────────────────────
    # Ultra-Tier Option: Claude Fable 5.2 ($8.00 in / $0.20 cached [97.5% hit rate] / $40.00 out)
    "claude-fable-5-2": {
        "input": 8.00,      # $8.00 / 1M prompt tokens
        "cached": 0.20,     # $0.20 / 1M cached tokens
        "output": 40.00,    # $40.00 / 1M completion tokens
    },
    "claude-fable-5.2": {
        "input": 8.00,
        "cached": 0.20,
        "output": 40.00,
    },
    # Fast / Low-Tier Option: Claude Haiku 5.5 (<=100k: $0.10 in / $0.01 cached [90% discount] / $0.50 out; >100k: 5x step-up)
    "claude-haiku-5-5": {
        "input": 0.10,      # $0.10 / 1M prompt tokens (<= 100k context)
        "cached": 0.01,     # $0.01 / 1M cached tokens (90% discount)
        "output": 0.50,     # $0.50 / 1M completion tokens (<= 100k context)
    },
    "claude-haiku-5.5": {
        "input": 0.10,
        "cached": 0.01,
        "output": 0.50,
    },
    # Balanced / Medium-Tier Option: Claude Sonnet 5.5 ($2.00 in / $0.10 cached [95% discount] / $10.00 out)
    "claude-sonnet-5-5": {
        "input": 2.00,      # $2.00 / 1M prompt tokens
        "cached": 0.10,     # $0.10 / 1M cached tokens (95% discount)
        "output": 10.00,    # $10.00 / 1M completion tokens
    },
    "claude-sonnet-5.5": {
        "input": 2.00,
        "cached": 0.10,
        "output": 10.00,
    },
    # Deep Reasoning / Strong-Tier Option: Claude Opus 5.5 ($4.00 in / $0.20 cached [95% discount] / $20.00 out)
    "claude-opus-5-5": {
        "input": 4.00,      # $4.00 / 1M prompt tokens
        "cached": 0.20,     # $0.20 / 1M cached tokens (95% discount)
        "output": 20.00,    # $20.00 / 1M completion tokens
    },
    "claude-opus-5.5": {
        "input": 4.00,
        "cached": 0.20,
        "output": 20.00,
    },
    # Legacy Anthropic Fast-Tier: Claude Sonnet 4.5 ($3.00 in / $0.30 cached [90% discount] / $15.00 out)
    "claude-sonnet-4-5": {
        "input": 3.00,      # $3.00 / 1M prompt tokens
        "cached": 0.30,     # $0.30 / 1M cached tokens (90% discount)
        "output": 15.00,    # $15.00 / 1M completion tokens
    },
    "claude-sonnet-4.5": {
        "input": 3.00,
        "cached": 0.30,
        "output": 15.00,
    },
    # Legacy Anthropic Strong-Tier: Claude Opus 4.5 ($5.00 in / $0.50 cached [90% discount] / $25.00 out)
    "claude-opus-4-5": {
        "input": 5.00,      # $5.00 / 1M prompt tokens
        "cached": 0.50,     # $0.50 / 1M cached tokens (90% discount)
        "output": 25.00,    # $25.00 / 1M completion tokens
    },
    "claude-opus-4.5": {
        "input": 5.00,
        "cached": 0.50,
        "output": 25.00,
    },
}

# Fallback baseline pricing by standardized tier when model name is unmapped
TIER_FALLBACK_PRICING: Dict[str, Dict[str, float]] = {
    "ultralow": MODEL_PRICING["claude-haiku-5-5"],
    "low": MODEL_PRICING["gemini-3.5-flash-lite"],
    "medium": MODEL_PRICING["gemini-helium"],
    "strong": MODEL_PRICING["gemini-4-neon"],
    "ultra": MODEL_PRICING["gemini-4-carbon"],
}


def _coerce_as_of_date(as_of: Optional[date | datetime | str] = None) -> date:
    """Normalize an optional ISO timestamp string, datetime, or date into a calendar `date` (defaults to today)."""
    if isinstance(as_of, datetime):
        return as_of.date()
    if isinstance(as_of, date):
        return as_of
    if isinstance(as_of, str) and len(as_of.strip()) >= 10:
        try:
            return date.fromisoformat(as_of.strip()[:10])
        except ValueError:
            pass
    return datetime.now().date()


def resolve_model_pricing(
    model_name: Optional[str] = None,
    tier: Optional[str] = None,
    input_tokens: int = 0,
    as_of: Optional[date | datetime | str] = None,
) -> Dict[str, float]:
    """
    Resolves the exact or fuzzy pricing rates ($ / 1M tokens) for a given model or tier.

    When prompt context exceeds `CONTEXT_STEPUP_THRESHOLD` (128,000 tokens), Google Gemini API
    doubles prompt input, cached token, and candidate output rates for the legacy Pro family.
    When evaluating Gemini 4 Argon (`gemini-4-argon`), `as_of` automatically selects promotional rates
    (`$2/$0.10/$10`) before `2026-12-01` and standard rates (`$4/$0.20/$20`) on or after `2026-12-01`.
    
    Args:
        model_name: Concrete model identifier (e.g. 'gemini-4-neon', 'gpt-5.4-mini')
        tier: Standardized capability tier ('low', 'medium', 'strong')
        input_tokens: Total prompt context length in tokens used to check for the >128k step-up threshold
        as_of: Optional run date/ISO timestamp so retrospective audits apply historical promo rates accurately.

    Returns:
        Dict with keys 'input', 'cached', 'output' containing rates per 1M tokens.
    """
    clean_model = (model_name or "").strip().lower()
    clean_tier = (tier or "").strip().lower()
    base_rates: Optional[Dict[str, float]] = None

    # 1. Exact match in catalog
    if clean_model in MODEL_PRICING:
        base_rates = MODEL_PRICING[clean_model]

    # 2. Fuzzy substring match in catalog (only if clean_model is non-empty)
    elif clean_model:
        for key, rates in MODEL_PRICING.items():
            if key in clean_model or clean_model in key:
                base_rates = rates
                break

        # 3. Model family heuristic patterns
        if base_rates is None:
            if "helium" in clean_model:
                base_rates = MODEL_PRICING["gemini-helium"]
            elif "hydrogen" in clean_model:
                base_rates = MODEL_PRICING["gemini-4-hydrogen"]
            elif "flash-lite" in clean_model:
                base_rates = MODEL_PRICING["gemini-3.5-flash-lite"]
            elif "3.8-flash" in clean_model or "3-8-flash" in clean_model:
                base_rates = MODEL_PRICING["gemini-3.8-flash"]
            elif "flash" in clean_model:
                base_rates = MODEL_PRICING["gemini-3.5-flash-lite"]
            elif "luna" in clean_model:
                base_rates = MODEL_PRICING["gpt-6-luna"]
            elif "mini" in clean_model:
                base_rates = MODEL_PRICING["gpt-5.4-mini"]
            elif "haiku" in clean_model:
                base_rates = MODEL_PRICING["claude-haiku-5-5"]
            elif "sonnet" in clean_model:
                base_rates = MODEL_PRICING["claude-sonnet-5-5"]
            elif "opus" in clean_model:
                base_rates = MODEL_PRICING["claude-opus-5-5"]
            elif "fable" in clean_model:
                base_rates = MODEL_PRICING["claude-fable-5-2"]
            elif "terra" in clean_model or "4o" in clean_model:
                base_rates = MODEL_PRICING["gpt-5.6-terra"]
            elif "carbon" in clean_model:
                base_rates = MODEL_PRICING["gemini-4-carbon"]
            elif "neon" in clean_model:
                base_rates = MODEL_PRICING["gemini-4-neon"]
            elif "argon" in clean_model or "pro" in clean_model:
                base_rates = MODEL_PRICING["gemini-4-argon"]
            elif "astra" in clean_model:
                base_rates = MODEL_PRICING["gpt-6-astra"]
            elif "sol" in clean_model or "o1" in clean_model:
                base_rates = MODEL_PRICING["gpt-5.6-sol"]

    # 4. Fall back to standardized tier
    if base_rates is None:
        if clean_tier in TIER_FALLBACK_PRICING:
            base_rates = TIER_FALLBACK_PRICING[clean_tier]
        else:
            # 5. Default safe fallback (strong tier)
            base_rates = TIER_FALLBACK_PRICING["strong"]

    # Date-aware cutover for Gemini 4 Argon (promo $2/$0.10/$10 prior to 2026-12-01; $4/$0.20/$20 starting 2026-12-01)
    # Strictly match Argon itself so generic tier="strong" fallbacks resolve to active Strong (Gemini 4 Neon).
    is_argon_target = "argon" in clean_model or base_rates is MODEL_PRICING["gemini-4-argon"]
    if is_argon_target:
        effective_date = _coerce_as_of_date(as_of)
        base_rates = ARGON_STANDARD_PRICING if effective_date >= ARGON_PROMO_END_DATE else ARGON_PROMO_PRICING

    # Date-aware cutover for legacy Gemini 3.8 Flash (introductory $0.75/$0.075/$3.75 prior to 2027-01-01; $1.50/$0.15/$7.50 starting 2027-01-01)
    is_flash38_target = (
        "3.8-flash" in clean_model
        or "3-8-flash" in clean_model
        or base_rates is MODEL_PRICING["gemini-3.8-flash"]
    )
    if is_flash38_target:
        effective_date = _coerce_as_of_date(as_of)
        base_rates = FLASH_38_STANDARD_PRICING if effective_date >= FLASH_38_PROMO_END_DATE else FLASH_38_PROMO_PRICING

    # 6. Apply context-length tier step-up:
    # - OpenAI GPT-6 Astra steps up >272k input tokens ($10/$1/$50 -> $20/$2/$75).
    # - Claude Haiku 5.5 steps up 5x above 100k input tokens ($0.10/$0.01/$0.50 -> $0.50/$0.05/$2.50).
    # - Legacy Gemini 1.5/2.5 Pro models double rates above 128k tokens.
    # - Gemini 4 (Carbon/Neon/Argon/Hydrogen), Gemini Helium, Flash-Lite 3.5, Claude Fable/Opus/Sonnet, and other OpenAI models stay flat.
    is_gpt6_astra = (
        clean_model == "gpt-6-astra"
        or ("astra" in clean_model and "6.2" not in clean_model and "6-2" not in clean_model)
    )
    if is_gpt6_astra and input_tokens > ASTRA_CONTEXT_STEPUP_THRESHOLD:
        return dict(ASTRA_LONG_CONTEXT_PRICING)

    if "haiku" in clean_model and input_tokens > HAIKU_CONTEXT_STEPUP_THRESHOLD:
        return {
            "input": round(base_rates["input"] * HAIKU_CONTEXT_STEPUP_MULTIPLIER, 6),
            "cached": round(base_rates["cached"] * HAIKU_CONTEXT_STEPUP_MULTIPLIER, 6),
            "output": round(base_rates["output"] * HAIKU_CONTEXT_STEPUP_MULTIPLIER, 6),
        }

    is_non_gemini_provider = any(
        tok in clean_model for tok in ("claude", "fable", "opus", "sonnet", "haiku", "gpt", "astra", "luna", "o1", "o3")
    )
    # Exclude flat-rate Gemini 4 (Carbon/Neon/Argon/Hydrogen), Gemini Helium, and Flash/Mini/Luna families even on tier-only lookups
    is_flat_gemini4_or_flash = (
        any(tok in clean_model for tok in ("carbon", "neon", "argon", "helium", "hydrogen", "flash", "mini", "luna"))
        or base_rates in (
            MODEL_PRICING["gemini-4-carbon"],
            MODEL_PRICING["gemini-4-neon"],
            MODEL_PRICING["gemini-helium"],
            MODEL_PRICING["gemini-4-helium"],
            MODEL_PRICING["gemini-4-hydrogen"],
            MODEL_PRICING["gemini-4-argon"],
            MODEL_PRICING["gemini-3.5-flash-lite"],
            FLASH_38_PROMO_PRICING,
            FLASH_38_STANDARD_PRICING,
        )
    )
    is_stepup_eligible = not is_non_gemini_provider and (
        clean_model in ("gemini-2.5-pro", "gemini-1.5-pro")
        or "pro" in clean_model
        or (clean_tier in ("ultra", "strong", "medium") and not is_flat_gemini4_or_flash)
    )
    if input_tokens > CONTEXT_STEPUP_THRESHOLD and is_stepup_eligible:
        return {
            "input": round(base_rates["input"] * CONTEXT_STEPUP_MULTIPLIER, 6),
            "cached": round(base_rates["cached"] * CONTEXT_STEPUP_MULTIPLIER, 6),
            "output": round(base_rates["output"] * CONTEXT_STEPUP_MULTIPLIER, 6),
        }

    return base_rates


def calculate_token_cost(
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
    model_name: Optional[str] = None,
    tier: Optional[str] = None,
    as_of: Optional[date | datetime | str] = None,
) -> float:
    """
    Computes total USD cost for a given token usage breakdown.

    Deducts `cached_tokens` from `input_tokens` so cached tokens are billed at
    their discounted cache rate and only net uncached prompt tokens pay full price.
    Applies the >128k context tier step-up if `input_tokens` exceeds 128,000 for legacy Pro models.

    Args:
        input_tokens: Total prompt token count (including cached tokens)
        output_tokens: Generated completion token count
        cached_tokens: Prompt tokens served from provider context cache
        model_name: Provider model name for rate resolution
        tier: Capability tier fallback
        as_of: Optional run date/ISO timestamp for historical rate accuracy

    Returns:
        Total estimated cost in USD rounded to 6 decimal places.
    """
    rates = resolve_model_pricing(model_name=model_name, tier=tier, input_tokens=input_tokens, as_of=as_of)

    # Prompt tokens that were NOT served from cache
    uncached_input = max(0, int(input_tokens or 0) - int(cached_tokens or 0))
    cached_input = min(int(input_tokens or 0), max(0, int(cached_tokens or 0)))
    completion = max(0, int(output_tokens or 0))

    # Calculate costs (rates are per 1M tokens)
    input_cost = (uncached_input * rates["input"]) / 1_000_000.0
    cached_cost = (cached_input * rates["cached"]) / 1_000_000.0
    output_cost = (completion * rates["output"]) / 1_000_000.0

    total_cost = input_cost + cached_cost + output_cost
    return round(total_cost, 6)


def calculate_cache_savings(
    input_tokens: int,
    cached_tokens: int,
    model_name: Optional[str] = None,
    tier: Optional[str] = None,
    as_of: Optional[date | datetime | str] = None,
) -> float:
    """
    Calculates the USD amount saved by prompt caching vs paying full input price.
    Applies the >128k context tier step-up if `input_tokens` exceeds 128,000 for legacy Pro models.
    """
    rates = resolve_model_pricing(model_name=model_name, tier=tier, input_tokens=input_tokens, as_of=as_of)
    cached_count = min(int(input_tokens or 0), max(0, int(cached_tokens or 0)))
    # Difference between full input rate and discounted cached rate
    discount_per_million = rates["input"] - rates["cached"]
    savings = (cached_count * discount_per_million) / 1_000_000.0
    return round(max(0.0, savings), 6)
