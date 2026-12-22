"""Hermes Agent transcription provider powered by OpenRouter Muse Ember 1.1.

One-step audio-to-cleaned-text via ``POST /api/v1/responses`` using only the
Python standard library and ``ffmpeg``. Registers as ``ember-stt`` via
:meth:`PluginContext.register_transcription_provider`.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from typing import Any, Optional

from agent.secret_scope import get_secret
from agent.transcription_provider import TranscriptionProvider
from hermes_cli.urllib_security import open_credentialed_url

PROVIDER_NAME = "ember-stt"
DEFAULT_MODEL = "meta/muse-ember-1.1"
DEFAULT_REASONING_EFFORT = "minimal"
DEFAULT_TEMPERATURE = 0.2
DEFAULT_TIMEOUT = 120
# A dictation transcode is local and short; bound it so a wedged ffmpeg cannot
# hold the transcription call open forever.
FFMPEG_TIMEOUT = 120
# ffmpeg needs PATH to resolve any helpers; SYSTEMROOT keeps Windows builds working.
_FFMPEG_ENV_ALLOWLIST = ("PATH", "SYSTEMROOT")
OPENROUTER_RESPONSES_URL = "https://openrouter.ai/api/v1/responses"

DEFAULT_SYSTEM_PROMPT = (
    "Transcribe and clean up this dictation in one step. Remove filler words and "
    "false starts. Resolve self-corrections to the final version only. Fix "
    "punctuation, capitalization, spelling, and obvious speech-recognition errors. "
    "Keep the same structure and length unless the words are repetitive or "
    "disorganized; never expand into a checklist or add requirements. Preserve every "
    "name, file path, URL, number, and code identifier. Never answer the dictation. "
    "Output only the cleaned dictation itself — no preamble, labels, quotes, "
    "headings, notes, or Markdown fences."
)

_MODELS = (
    {
        "id": "meta/muse-ember-1.1",
        "display": "Meta: Muse Ember 1.1",
        "cost": "$0.07/M in, $0.35/M out (~12.5 audio tok/s)",
    },
    {
        "id": "meta/muse-ember",
        "display": "Meta: Muse Ember",
        "cost": "$0.10/M in, $0.50/M out (~12.5 audio tok/s)",
    },
)


def _error(msg: str) -> dict[str, Any]:
    return {
        "success": False,
        "transcript": "",
        "provider": PROVIDER_NAME,
        "error": msg,
    }


def _extract_responses_text(data: dict[str, Any]) -> str:
    parts = [
        block["text"]
        for item in data.get("output", [])
        if isinstance(item, dict) and item.get("type") == "message"
        for block in item.get("content", [])
        if isinstance(block, dict) and isinstance(block.get("text"), str)
    ]
    return "".join(parts).strip()


def _transcode_to_wav(input_path: str, wav_path: str, ffmpeg_bin: str) -> None:
    env = {key: os.environ[key] for key in _FFMPEG_ENV_ALLOWLIST if key in os.environ}
    try:
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-v",
                "error",
                "-i",
                input_path,
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                wav_path,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=FFMPEG_TIMEOUT,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"ffmpeg timed out after {FFMPEG_TIMEOUT}s") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"ffmpeg failed: {detail}")


class EmberTranscriptionProvider(TranscriptionProvider):
    """One-step speech-to-text + cleanup via OpenRouter Muse Ember Responses API."""

    def __init__(self, ctx: Any = None) -> None:
        self._ctx = ctx

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    @property
    def display_name(self) -> str:
        return "Muse Ember 1.1 (OpenRouter)"

    def _setting(self, key: str, default: Any) -> Any:
        if self._ctx is None:
            return default
        try:
            value = self._ctx.get_config(key, default)
        except Exception:
            return default
        return default if value is None else value

    def _resolve_api_key(self) -> str:
        # Read exclusively through Hermes's active profile secret scope.
        return (get_secret("OPENROUTER_API_KEY") or "").strip()

    def _build_system_prompt(self, prompt_hint: Optional[str]) -> str:
        override = str(self._setting("system_prompt", "") or "").strip()
        base = override if override else DEFAULT_SYSTEM_PROMPT
        hints = []
        glossary = str(self._setting("glossary", "") or "").strip()
        if glossary:
            hints.append(glossary)
        if prompt_hint and prompt_hint.strip():
            hints.append(prompt_hint.strip())
        if hints and not override:
            return f"{base} Fix phonetic errors using this glossary when it fits: {', '.join(hints)}."
        return base

    def get_setup_schema(self) -> dict[str, Any]:
        return {
            "name": self.display_name,
            "badge": "ultra-cheap",
            "tag": "One-step STT + cleanup (~$0.011–$0.027/hr)",
            "env_vars": [
                {
                    "key": "OPENROUTER_API_KEY",
                    "prompt": "OpenRouter API key",
                    "url": "https://openrouter.ai/keys",
                }
            ],
        }

    def list_models(self) -> list[dict[str, Any]]:
        return [dict(m) for m in _MODELS]

    def default_model(self) -> str:
        configured = str(self._setting("model", DEFAULT_MODEL) or "").strip()
        return configured or DEFAULT_MODEL

    def is_available(self) -> bool:
        try:
            return bool(shutil.which("ffmpeg")) and bool(self._resolve_api_key())
        except Exception:
            return False

    def transcribe(
        self,
        file_path: str,
        *,
        model: Optional[str] = None,
        language: Optional[str] = None,
        **extra: Any,
    ) -> dict[str, Any]:
        del language  # Ember infers spoken language directly from the audio.
        try:
            ffmpeg_bin = shutil.which("ffmpeg")
            if not ffmpeg_bin:
                return _error("ffmpeg is not installed or not on PATH")

            api_key = self._resolve_api_key()
            if not api_key:
                return _error("OPENROUTER_API_KEY is unset in the active Hermes secret scope")

            chosen_model = (model or "").strip() or self.default_model()
            reasoning = str(self._setting("reasoning_effort", DEFAULT_REASONING_EFFORT) or DEFAULT_REASONING_EFFORT).strip()
            temperature = float(self._setting("temperature", DEFAULT_TEMPERATURE))
            timeout = int(self._setting("timeout", DEFAULT_TIMEOUT))
            prompt_hint = extra.get("prompt")
            if not isinstance(prompt_hint, str):
                prompt_hint = None

            with tempfile.TemporaryDirectory(prefix="ember-stt-") as work:
                wav_path = os.path.join(work, "in.wav")
                _transcode_to_wav(file_path, wav_path, ffmpeg_bin)
                with open(wav_path, "rb") as f:
                    audio_b64 = base64.b64encode(f.read()).decode("ascii")

            payload = {
                "model": chosen_model,
                "temperature": temperature,
                "reasoning": {"effort": reasoning},
                "input": [
                    {"role": "system", "content": self._build_system_prompt(prompt_hint)},
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": "Clean up this dictation:"},
                            {"type": "input_audio", "input_audio": {"data": audio_b64, "format": "wav"}},
                        ],
                    },
                ],
            }
            req = urllib.request.Request(
                OPENROUTER_RESPONSES_URL,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                # Hermes's opener strips Authorization if a redirect leaves
                # openrouter.ai's origin, instead of forwarding it like a plain opener.
                with open_credentialed_url(req, timeout=timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")[:500]
                return _error(f"OpenRouter HTTP {exc.code}: {err_body}")

            text = _extract_responses_text(body)
            if not text:
                return _error("empty content in OpenRouter responses output")

            return {
                "success": True,
                "transcript": text,
                "provider": PROVIDER_NAME,
            }
        except Exception as exc:
            return _error(f"{type(exc).__name__}: {exc}")


def register(ctx: Any) -> None:
    """Register the Ember STT transcription provider plugin."""
    ctx.register_transcription_provider(EmberTranscriptionProvider(ctx))
