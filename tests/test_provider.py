"""Unit tests for the Hermes Ember STT transcription provider plugin."""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import types
import unittest
import urllib.error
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

# The plugin imports Hermes's credentialed URL opener. Stub it here so the suite
# stays stdlib-only; individual tests patch ``_MOD.open_credentialed_url``.
_hermes_cli = types.ModuleType("hermes_cli")
_urllib_security = types.ModuleType("hermes_cli.urllib_security")


def _unpatched_open_credentialed_url(*args, **kwargs):
    raise AssertionError("open_credentialed_url must be patched in tests")


_urllib_security.open_credentialed_url = _unpatched_open_credentialed_url  # type: ignore[attr-defined]

sys.modules["agent"] = _agent
sys.modules["agent.secret_scope"] = _secret_scope
sys.modules["agent.transcription_provider"] = _tp
sys.modules["hermes_cli"] = _hermes_cli
sys.modules["hermes_cli.urllib_security"] = _urllib_security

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


def _fake_transcode(_inp, wav_path, _ff):
    Path(wav_path).write_bytes(b"RIFFfake")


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
            mock.patch.dict(_MOD.os.environ, {"OPENROUTER_API_KEY": "should-not-be-read"}, clear=True),
        ):
            self.assertFalse(provider.is_available())
            res = provider.transcribe("/tmp/missing.wav")
        self.assertFalse(res["success"])
        self.assertEqual(res["transcript"], "")
        self.assertEqual(res["provider"], "ember-stt")
        self.assertIn("OPENROUTER_API_KEY", res["error"])

    def test_secret_scope_key_and_success(self):
        ctx = _FakeCtx({"glossary": "NixOS,PipeWire"})
        provider = _MOD.EmberTranscriptionProvider(ctx)

        captured = {}

        def fake_open_credentialed_url(req, *, timeout):
            captured["url"] = req.full_url
            captured["method"] = req.get_method()
            captured["auth"] = req.get_header("Authorization")
            captured["content_type"] = req.get_header("Content-type")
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
            mock.patch.object(_MOD, "get_secret", return_value="sk-or-test"),
            mock.patch.object(_MOD, "_transcode_to_wav", side_effect=_fake_transcode),
            mock.patch.object(_MOD, "open_credentialed_url", side_effect=fake_open_credentialed_url) as opener,
            mock.patch.object(_MOD.urllib.request, "urlopen") as plain_urlopen,
        ):
            self.assertTrue(provider.is_available())
            res = provider.transcribe("/tmp/in.ogg", prompt="OpenRouter")

        self.assertEqual(res, {"success": True, "transcript": "Hello NixOS!", "provider": "ember-stt"})
        # The credentialed opener is the only HTTP path; plain urlopen is never used.
        opener.assert_called_once()
        plain_urlopen.assert_not_called()
        self.assertEqual(captured["url"], _MOD.OPENROUTER_RESPONSES_URL)
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["auth"], "Bearer sk-or-test")
        self.assertEqual(captured["content_type"], "application/json")
        self.assertEqual(captured["timeout"], _MOD.DEFAULT_TIMEOUT)
        self.assertEqual(captured["payload"]["reasoning"], {"effort": "minimal"})
        self.assertIn("NixOS,PipeWire", captured["payload"]["input"][0]["content"])
        self.assertIn("OpenRouter", captured["payload"]["input"][0]["content"])

    def test_empty_output_returns_error_envelope(self):
        provider = _MOD.EmberTranscriptionProvider(_FakeCtx())

        with (
            mock.patch.object(_MOD.shutil, "which", return_value="/usr/bin/ffmpeg"),
            mock.patch.object(_MOD, "get_secret", return_value="sk-or-test"),
            mock.patch.object(_MOD, "_transcode_to_wav", side_effect=_fake_transcode),
            mock.patch.object(
                _MOD,
                "open_credentialed_url",
                return_value=_FakeHTTPResp(json.dumps({"output": []}).encode("utf-8")),
            ),
        ):
            res = provider.transcribe("/tmp/in.ogg")

        self.assertFalse(res["success"])
        self.assertIn("empty content", res["error"])

    def test_http_error_returns_error_envelope(self):
        provider = _MOD.EmberTranscriptionProvider(_FakeCtx())

        def fake_open_credentialed_url(req, *, timeout):
            raise urllib.error.HTTPError(
                req.full_url,
                401,
                "Unauthorized",
                {},
                io.BytesIO(b'{"error":{"message":"invalid key"}}'),
            )

        with (
            mock.patch.object(_MOD.shutil, "which", return_value="/usr/bin/ffmpeg"),
            mock.patch.object(_MOD, "get_secret", return_value="sk-or-test"),
            mock.patch.object(_MOD, "_transcode_to_wav", side_effect=_fake_transcode),
            mock.patch.object(_MOD, "open_credentialed_url", side_effect=fake_open_credentialed_url),
        ):
            res = provider.transcribe("/tmp/in.ogg")

        self.assertFalse(res["success"])
        self.assertIn("OpenRouter HTTP 401", res["error"])
        self.assertIn("invalid key", res["error"])

    def test_transcode_bounds_subprocess_and_passes_minimal_env(self):
        captured = {}

        def fake_run(args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

        with (
            mock.patch.object(_MOD.subprocess, "run", side_effect=fake_run),
            mock.patch.dict(
                _MOD.os.environ,
                {"PATH": "/usr/bin:/bin", "HOME": "/home/someone", "OPENROUTER_API_KEY": "secret"},
                clear=True,
            ),
        ):
            _MOD._transcode_to_wav("/tmp/in.ogg", "/tmp/out.wav", "/usr/bin/ffmpeg")

        self.assertEqual(captured["kwargs"]["timeout"], _MOD.FFMPEG_TIMEOUT)
        self.assertEqual(captured["kwargs"]["env"], {"PATH": "/usr/bin:/bin"})
        self.assertNotIn("OPENROUTER_API_KEY", captured["kwargs"]["env"])
        self.assertNotIn("HOME", captured["kwargs"]["env"])

    def test_ffmpeg_timeout_returns_error_envelope(self):
        provider = _MOD.EmberTranscriptionProvider(_FakeCtx())

        with (
            mock.patch.object(_MOD.shutil, "which", return_value="/usr/bin/ffmpeg"),
            mock.patch.object(_MOD, "get_secret", return_value="sk-or-test"),
            mock.patch.object(
                _MOD.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(cmd=["/usr/bin/ffmpeg"], timeout=_MOD.FFMPEG_TIMEOUT),
            ),
        ):
            res = provider.transcribe("/tmp/in.ogg")

        self.assertFalse(res["success"])
        self.assertEqual(res["transcript"], "")
        self.assertEqual(res["provider"], "ember-stt")
        self.assertIn("ffmpeg timed out", res["error"])


if __name__ == "__main__":
    unittest.main()
