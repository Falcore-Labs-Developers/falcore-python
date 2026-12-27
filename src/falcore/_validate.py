"""Checks that run before a request leaves your machine, so a typo is a clear local error instead of a round trip.

Every limit here is the live API's own (`GET /v1/openapi.json` and the Catalyst constants). If the server ever allows more,
the server is still the judge: these checks only stop requests it would refuse."""

from __future__ import annotations

import re
from typing import Any

from ._exceptions import InvalidRequestError

ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,159}$")

WAVE_MODEL = "wave-apex-v1"
WAVE_MODELS = (WAVE_MODEL,)
# Spellings people reasonably type. They are mapped to the real name before the request is sent.
WAVE_MODEL_ALIASES = {
    "wave-apex": WAVE_MODEL,
    "wave-apex-1": WAVE_MODEL,
    "wave-apex-v1": WAVE_MODEL,
    "wave_apex_v1": WAVE_MODEL,
}

COMPOSER_MODEL = "composer-omni-2.5"
COMPOSER_MODELS = ("composer-omni-2.5", "composer-omni-2.0", "wave-composer-omni-v1", "wave-composer-pulse-v1")
COMPOSER_MODEL_ALIASES = {
    "composer-omni-25": COMPOSER_MODEL,
    "composer-omni": COMPOSER_MODEL,
    "composer-omni-2": "composer-omni-2.0",
}

EFFORTS = ("low", "medium")
EFFORT_ALIASES = {"mid": "medium"}

DOWNLOAD_FORMATS = ("mp3", "wav", "flac", "ogg", "mid", "midi", "mp4")
DISPOSITIONS = ("attachment", "inline")

STEPS = (10, 50)
GUIDANCE_SCALE = (1.0, 10.0)
MAX_DURATION = 300.0
MAX_PROMPT = 8000
MAX_PROMPTS = 50
MAX_EXPIRES_IN = 365 * 24 * 3600


def bad(field: str, message: str) -> InvalidRequestError:
    return InvalidRequestError(
        f"{field}: {message}",
        status=422,
        code="INVALID_REQUEST",
        details=[{"field": field, "message": message, "client_side": True}],
    )


def model(value: str, *, valid: tuple[str, ...], aliases: dict[str, str]) -> str:
    key = str(value).strip().lower()
    key = aliases.get(key, key)
    if key not in valid:
        raise bad("model", f"unknown model {value!r}. Use one of: {', '.join(valid)}.")
    return key


def effort(value: str | None) -> str | None:
    if value is None:
        return None
    key = str(value).strip().lower()
    key = EFFORT_ALIASES.get(key, key)
    if key not in EFFORTS:
        raise bad("effort", f"unknown effort {value!r}. Use 'low' or 'medium' ('mid' also works).")
    return key


def number(
    field: str, value: Any, low: float | None, high: float | None, *, integer: bool = False, exclusive_low: bool = False
) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (integer and not isinstance(value, int)):
        raise bad(field, f"must be {'an integer' if integer else 'a number'}, got {value!r}.")
    if (low is not None and (value <= low if exclusive_low else value < low)) or (high is not None and value > high):
        lo = f"more than {low}" if exclusive_low else f"at least {low}"
        raise bad(field, f"must be {lo}" + (f" and at most {high}" if high is not None else "") + f", got {value!r}.")


def prompt(value: str | None, *, required: bool = False, field: str = "prompt") -> None:
    if value is None:
        if required:
            raise bad(field, "is required.")
        return
    if not isinstance(value, str) or not value.strip():
        raise bad(field, "must be a non-empty string.")
    if len(value) > MAX_PROMPT:
        raise bad(field, f"is {len(value)} characters; the limit is {MAX_PROMPT}.")


def prompts(value: list[str] | None) -> None:
    if value is None:
        return
    if not value or len(value) > MAX_PROMPTS:
        raise bad("prompts", f"needs 1 to {MAX_PROMPTS} prompts, got {len(value)}.")
    for i, p in enumerate(value):
        prompt(p, field=f"prompts[{i}]")


def identifier(field: str, value: str | None) -> None:
    if value is not None and not (isinstance(value, str) and ID_PATTERN.match(value)):
        raise bad(
            field,
            "must start with a letter or digit and use only letters, digits, '.', '_', ':' and '-' (max 160 characters).",
        )


def fmt(value: str | None) -> str | None:
    if value is None:
        return None
    key = str(value).strip().lower().lstrip(".")
    if key not in DOWNLOAD_FORMATS:
        raise bad("format", f"unsupported format {value!r}. Use one of: {', '.join(DOWNLOAD_FORMATS)}.")
    return key


def disposition(value: str | None) -> None:
    if value is not None and value not in DISPOSITIONS:
        raise bad("disposition", "must be 'attachment' or 'inline'.")


def check_wave(
    prompt_: str | None,
    prompts_: list[str] | None,
    model_: str,
    steps: Any,
    guidance: Any,
    duration: Any,
    session_id: str | None,
    client: Any,
) -> tuple[str, str]:
    if prompt_ is None and not prompts_:
        raise bad("prompt", "give a prompt or a list of prompts.")
    if prompt_ is not None and prompts_:
        raise bad("prompt", "give prompt or prompts, not both.")
    prompt(prompt_)
    prompts(prompts_)
    number("steps", steps, STEPS[0], STEPS[1], integer=True)
    number("guidance_scale", guidance, GUIDANCE_SCALE[0], GUIDANCE_SCALE[1])
    number("duration", duration, 0, MAX_DURATION, exclusive_low=True)
    identifier("session_id", session_id)
    return model(model_, valid=WAVE_MODELS, aliases=WAVE_MODEL_ALIASES), client._sid(session_id)


def check_compose(
    prompt_: str, model_: str, effort_: str | None, duration: Any, session_id: str | None, client: Any
) -> tuple[str, str | None, str]:
    prompt(prompt_, required=True)
    number("duration", duration, 0, MAX_DURATION, exclusive_low=True)
    identifier("session_id", session_id)
    return (
        model(model_, valid=COMPOSER_MODELS, aliases=COMPOSER_MODEL_ALIASES),
        effort(effort_),
        client._sid(session_id),
    )
