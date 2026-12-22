# hermes-ember-stt

Native **Hermes Agent** transcription provider plugin powered by Meta's **Muse Ember 1.1** on OpenRouter's Responses API — **one-step audio -> cleaned transcript** for **~$0.011–$0.027/hr**, with **zero pip dependencies**.

Companion repo to the standalone CLI: **[github.com/codebam/ember-stt](https://github.com/codebam/ember-stt)**.

---

## Why use this instead of Whisper?

- **~14x–30x cheaper** — `meta/muse-ember-1.1` costs **$0.07 / 1M input tokens** and **$0.35 / 1M output tokens** (~12.5 audio tokens/sec). Real measured receipt on a 10-second spoken clip (with full cleanup prompt + glossary): **`$0.0000738`** (385 in / 136 out / 95 reasoning tokens).
  - 10s dictations -> **~$0.027 / hr**
  - Continuous 1-min+ voice notes -> **~$0.011–$0.012 / hr**
  - OpenAI `whisper-1` baseline -> **$0.36 / hr** (raw transcript only — before any cleanup LLM pass)
- **One round-trip cleanup** — strips filler words, resolves self-corrections, fixes punctuation, and snaps phonetic errors to your `glossary` and `stt.prompt` hints.
- **Zero pip dependencies** — pure Python standard library (`urllib.request`, `base64`, `json`, `tempfile`), Hermes's `hermes_cli.urllib_security.open_credentialed_url` helper, and `ffmpeg`.
- **Multi-profile safe** — reads `OPENROUTER_API_KEY` exclusively via `agent.secret_scope.get_secret()` (never `os.environ` or credential files), honoring Hermes's per-profile secret isolation; the HTTP call uses Hermes's credentialed URL opener so a redirect to another origin never carries the `Authorization` header.
- **First-class Hermes provider** — registers as `ember-stt` via `ctx.register_transcription_provider` and shows up in `hermes tools`.

---

## Install

### Hermes CLI

```bash
hermes plugins install github:codebam/hermes-ember-stt
```

### Nix flake (declarative)

```nix
{
  inputs.hermes-ember-stt.url = "github:codebam/hermes-ember-stt";

  outputs = { hermes-ember-stt, ... }: {
    # Link hermes-ember-stt.packages.x86_64-linux.default into
    # ~/.hermes/plugins/nix-managed-ember-stt
  };
}
```

### Requirements

- Hermes Agent `>=0.22.0` (for `hermes_cli.urllib_security.open_credentialed_url`)
- `ffmpeg` on `PATH`
- `OPENROUTER_API_KEY` configured in Hermes's secret scope (`~/.hermes/.env` or profile secrets)

---

## Configuration

In `~/.hermes/config.yaml`:

```yaml
stt:
  enabled: true
  provider: ember-stt
  language: en

plugins:
  entries:
    ember-stt:
      enabled: true
      settings:
        model: meta/muse-ember-1.1
        reasoning_effort: minimal   # minimal|low|medium|high ('none' is rejected by Meta)
        temperature: 0.2
        timeout: 120
        glossary: "NixOS,Home Manager,PipeWire,OpenRouter"
```

Hermes's `stt.prompt` (or a `pre_transcription` hook's `prompt`) is automatically merged with `glossary` as a vocabulary hint.

---

## Validation & tests

```bash
# Run unit tests (zero deps)
python3 -m unittest discover -s tests

# Validate against Hermes admission checks
hermes plugins validate --install-deps .
```

## Disclosure

- **Network**: sends base64-encoded 16 kHz mono WAV audio, your prompt/glossary text, and `OPENROUTER_API_KEY` over HTTPS to `https://openrouter.ai/api/v1/responses` through Hermes's `open_credentialed_url` opener (cross-origin redirects do not receive the `Authorization` header).
- **Subprocess**: runs `ffmpeg` locally (bounded by a 120 s timeout and a minimal environment carrying `PATH`) to transcode the input audio file to 16 kHz mono PCM WAV.
- **Filesystem**: reads only the input audio path passed by Hermes and writes a temporary WAV inside `tempfile.TemporaryDirectory`, deleted immediately after encoding.
- **Credentials**: read exclusively via `agent.secret_scope.get_secret("OPENROUTER_API_KEY")`.
- **None of the following**: no tools, hooks, middleware, telemetry, self-updater, credential files, or background processes.

## Notes

- Uses `POST /api/v1/responses` (OpenRouter's Meta endpoint does not support `input_audio` on `/chat/completions`).
- `reasoning_effort` defaults to `minimal` because `meta/muse-ember-1.1` requires reasoning and rejects `none`.
- `provider.name` is `ember-stt`, so it never collides with Hermes's built-in STT providers (`local`, `local_command`, `openai`, `groq`, `deepinfra`, `elevenlabs`, `gemini`, `mistral`, `xai`).

## License

[MIT](LICENSE)
