"""Unit tests for the Hermes Ember STT transcription provider plugin."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

# Lightweight stubs so tests run without importing the full Hermes runtime.
_agent = types.ModuleType("agent")
_secret_scope = types.ModuleType("agent.secret_scope")
_secret_scope.get_secret = lambda name, default=None: None  # type: ignore[attr-defined]
_tp = types.ModuleType("agent.transcription_provider")


class _StubTranscriptionProvider:
    @property
    def display_name(self) -> str:
        return self.name.title()  # type: ignore[attr-defined]


_tp.TranscriptionProvider = _StubTranscriptionProvider  # type: ignore[attr-defined]
sys.modules.setdefault("agent", _agent)
sys.modules.setdefault("agent.secret_scope", _secret_scope)
sys.modules.setdefault("agent.transcription_provider", _tp)

_SPEC = importlib.util.spec_from_file_location("hermes_ember_stt", Path(__file__).parents[1] / "__init__.py")
assert _SPEC and _SPEC.loader
_MOD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MOD)


class _FakeCtx:
    def __init__(self, settings=None):
        self._settings = settings or {}
        self.registered = []

    def get_config(self, key, default=None):
        return self._settings.get(key, default)

    def register_transcription_provider(self, provider):
        self.registered.append(provider)


class _FakeHTTPResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class EmberSttPluginTest(unittest.TestCase):
    def test_register_registers_provider(self):
        ctx = _FakeCtx()
        _MOD.register(ctx)
        self.assertEqual(len(ctx.registered), 1)
        self.assertEqual(ctx.registered[0].name, "ember-stt")

    def test_missing_key_returns_error_envelope(self):
        provider = _MOD.EmberTranscriptionProvider(_FakeCtx())
        with (
            mock.patch.object(_MOD.shutil, "which", return_value="/usr/bin/ffmpeg"),
            mock.patch.object(_MOD, "get_secret", return_value=None),
            mock.patch.dict(_MOD.os.environ, {}, clear=True),
        ):
            self.assertFalse(provider.is_available())
            res = provider.transcribe("/tmp/missing.wav")
        self.assertFalse(res["success"])
        self.assertEqual(res["transcript"], "")
        self.assertEqual(res["provider"], "ember-stt")
        self.assertIn("OPENROUTER_API_KEY", res["error"])

    def test_key_file_fallback_and_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "key"
            key_file.write_text("sk-or-test\n", encoding="utf-8")
            ctx = _FakeCtx({"key_file": str(key_file), "glossary": "NixOS,PipeWire"})
            provider = _MOD.EmberTranscriptionProvider(ctx)

            def fake_transcode(_inp, wav_path, _ff):
                Path(wav_path).write_bytes(b"RIFFfake")

            captured = {}

            def fake_urlopen(req, timeout=0):
                captured["auth"] = req.get_header("Authorization")
                captured["payload"] = json.loads(req.data.decode("utf-8"))
                captured["timeout"] = timeout
                return _FakeHTTPResp(
                    json.dumps(
                        {
                            "output": [
                                {"type": "reasoning", "summary": []},
                                {
                                    "type": "message",
                                    "content": [{"type": "output_text", "text": "  Hello NixOS!  "}],
                                },
                            ]
                        }
                    ).encode("utf-8")
                )

            with (
                mock.patch.object(_MOD.shutil, "which", return_value="/usr/bin/ffmpeg"),
                mock.patch.object(_MOD, "get_secret", return_value=None),
                mock.patch.object(_MOD, "_transcode_to_wav", side_effect=fake_transcode),
                mock.patch.object(_MOD.urllib.request, "urlopen", side_effect=fake_urlopen),
            ):
                self.assertTrue(provider.is_available())
                res = provider.transcribe("/tmp/in.ogg", prompt="OpenRouter")

        self.assertEqual(res, {"success": True, "transcript": "Hello NixOS!", "provider": "ember-stt"})
        self.assertEqual(captured["auth"], "Bearer sk-or-test")
        self.assertEqual(captured["payload"]["reasoning"], {"effort": "minimal"})
        self.assertIn("NixOS,PipeWire", captured["payload"]["input"][0]["content"])
        self.assertIn("OpenRouter", captured["payload"]["input"][0]["content"])

    def test_empty_output_returns_error_envelope(self):
        provider = _MOD.EmberTranscriptionProvider(_FakeCtx())

        def fake_transcode(_inp, wav_path, _ff):
            Path(wav_path).write_bytes(b"RIFFfake")

        with (
            mock.patch.object(_MOD.shutil, "which", return_value="/usr/bin/ffmpeg"),
            mock.patch.object(_MOD, "get_secret", return_value="sk-or-test"),
            mock.patch.object(_MOD, "_transcode_to_wav", side_effect=fake_transcode),
            mock.patch.object(
                _MOD.urllib.request,
                "urlopen",
                return_value=_FakeHTTPResp(json.dumps({"output": []}).encode("utf-8")),
            ),
        ):
            res = provider.transcribe("/tmp/in.ogg")

        self.assertFalse(res["success"])
        self.assertIn("empty content", res["error"])


if __name__ == "__main__":
    unittest.main()
