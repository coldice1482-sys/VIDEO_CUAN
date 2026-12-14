"""Tests for the VIDEO_CUAN additions (autoclip.cuan)."""

from __future__ import annotations

import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest
from autoclip import config
from autoclip.cuan import longform, narration, policy, rights, tts
from autoclip.cuan.metadata import build_description
from autoclip.cuan.modes import apply_mode, tts_backend_name
from typer.testing import CliRunner

HAS_FFMPEG = shutil.which("ffmpeg") is not None


def _record(**kw) -> rights.RightsRecord:
    base = {
        "source_id": "src1",
        "creator_name": "Kreator A",
        "channel_url": "https://youtube.com/@kreatora",
        "permission_type": "written_permission",
        "proof": "https://example.com/izin.png",
        "terms": "maks 60 detik, wajib kredit",
        "monetization_allowed": True,
    }
    base.update(kw)
    return rights.RightsRecord(**base)


# --- modes ---------------------------------------------------------------


def test_mode_switch_selects_provider_and_tts():
    s = config.Settings()
    s.cuan.mode = "offline"
    assert apply_mode(s).active_provider == "ollama"
    assert tts_backend_name(s) == "piper"
    s.cuan.mode = "online"
    assert apply_mode(s).active_provider == "gemini"
    assert tts_backend_name(s) == "google"


def test_url_ingest_is_off_by_default():
    assert config.Settings().cuan.allow_url_ingest is False


def test_cli_refuses_youtube_url():
    from autoclip.cli import app

    result = CliRunner().invoke(app, ["clip", "https://www.youtube.com/watch?v=abc"])
    assert result.exit_code == 1
    assert "dimatikan" in result.output


# --- rights --------------------------------------------------------------


def test_rights_roundtrip_and_ok():
    rights.save(_record())
    loaded = rights.load("src1")
    assert loaded is not None and loaded.creator_name == "Kreator A"
    assert not [i for i in rights.check(loaded) if i.level == "block"]


def test_rights_missing_blocks():
    assert rights.check(None)[0].level == "block"


@pytest.mark.parametrize(
    "kw",
    [
        {"proof": ""},
        {"monetization_allowed": False},
        {"expires": date(2020, 1, 1)},
    ],
)
def test_rights_blockers(kw):
    issues = rights.check(_record(**kw), today=date(2026, 12, 14))
    assert any(i.level == "block" for i in issues)


# --- tts -----------------------------------------------------------------


def test_split_text_respects_limit():
    text = "Kalimat pertama. " * 200
    chunks = tts.split_text(text, max_chars=100)
    assert all(len(c) <= 100 for c in chunks)
    assert "".join(chunks).replace(" ", "") == text.replace(" ", "")


def test_google_body_language_from_voice():
    body = tts.google_request_body("halo", "id-ID-Chirp3-HD-Achernar", 1.1)
    assert body["voice"] == {"languageCode": "id-ID", "name": "id-ID-Chirp3-HD-Achernar"}
    assert body["audioConfig"]["audioEncoding"] == "LINEAR16"


def test_piper_command():
    cmd = tts.piper_command("piper", "m.onnx", Path("o.wav"))
    assert cmd == ["piper", "--model", "m.onnx", "--output_file", "o.wav"]


def test_missing_piper_model_explains():
    with pytest.raises(tts.TTSError, match="Piper"):
        tts.synthesize("halo", Path("x.wav"), config.Settings(), backend="piper")


def test_missing_google_key_explains(monkeypatch):
    monkeypatch.setattr(tts, "require_secret", lambda *a, **k: None)
    with pytest.raises(tts.TTSError, match="google_tts"):
        tts.synthesize("halo", Path("x.wav"), config.Settings(), backend="google")


# --- narration -----------------------------------------------------------


def test_script_text_roundtrip():
    s = narration.NarrationScript(intro="Halo.", outro="Sampai jumpa.", bridges=["Lanjut."])
    back = narration.NarrationScript.from_text(s.to_text())
    assert back == s


def test_mix_filter_ducks_during_narration():
    graph = narration.build_mix_filter([(0.0, 4.0), (20.0, 3.0)], duck_volume=0.2)
    assert "between(t,0.000,4.000)+between(t,20.000,23.000)" in graph
    assert "adelay=20000" in graph
    assert "amix=inputs=3" in graph


# --- policy --------------------------------------------------------------


def _facts(**kw) -> policy.VideoFacts:
    base = {
        "kind": "shorts",
        "duration_s": 45,
        "narration_s": 10,
        "longest_original_s": 45,
        "width": 1080,
        "height": 1920,
        "title": "Pelajaran dari obrolan ini",
        "description": (
            "Sumber video: Kreator A https://youtube.com/@kreatora (dengan izin kreator)"
        ),
        "rights": [_record()],
    }
    base.update(kw)
    return policy.VideoFacts(**base)


def test_policy_clean_shorts_not_blocked():
    report = policy.evaluate(_facts())
    assert not report.blocked


def test_policy_blocks_missing_credit():
    assert policy.evaluate(_facts(description="tanpa kredit")).blocked


def test_policy_blocks_long_shorts():
    assert policy.evaluate(_facts(duration_s=200)).blocked


def test_policy_blocks_segment_over_creator_limit():
    report = policy.evaluate(_facts(rights=[_record(max_segment_s=30)]))
    assert report.blocked


def test_policy_longform_needs_commentary():
    facts = _facts(kind="longform", duration_s=600, narration_s=30, width=1920, height=1080)
    assert policy.evaluate(facts).blocked
    facts.narration_s = 200
    assert not policy.evaluate(facts).blocked


def test_policy_blocks_impersonation():
    assert policy.evaluate(_facts(voice_imitates_real_person=True)).blocked


def test_policy_markdown_has_verdict():
    md = policy.evaluate(_facts()).to_markdown()
    assert "Cek kebijakan YouTube" in md


def test_description_contains_credit_and_disclosure():
    desc = build_description(summary="Ringkasan", records=[_record()], chapters="0:00 Pembuka")
    assert "Kreator A" in desc and "text-to-speech" in desc and "0:00 Pembuka" in desc


def test_chapters_start_at_zero():
    text = longform.chapters_text([longform.Chapter(5, "A"), longform.Chapter(70, "B")])
    assert text.splitlines()[0] == "0:00 Pembuka"
    assert "1:10 B" in text


# --- real ffmpeg ---------------------------------------------------------


def _make_clip(path: Path, seconds: float, size: str = "640x360") -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error",
         "-f", "lavfi", "-i", f"testsrc=size={size}:rate=30:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=300:duration={seconds}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )  # fmt: skip
    return path


def _make_wav(path: Path, seconds: float) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
         "-i", f"sine=frequency=800:duration={seconds}", "-ar", "48000", str(path)],
        check=True,
    )  # fmt: skip
    return path


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_mix_voiceover_real(tmp_path):
    clip = _make_clip(tmp_path / "c.mp4", 8)
    a = _make_wav(tmp_path / "a.wav", 2)
    b = _make_wav(tmp_path / "b.wav", 1.5)
    out = narration.mix_voiceover(clip, [(a, 0.0), (b, 6.0)], tmp_path / "o.mp4")
    from autoclip.pipeline import ffmpeg

    info = ffmpeg.probe(out)
    assert info.has_audio and abs(info.duration_s - 8) < 0.3


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_mix_rejects_narration_longer_than_clip(tmp_path):
    clip = _make_clip(tmp_path / "c.mp4", 3)
    a = _make_wav(tmp_path / "a.wav", 5)
    with pytest.raises(ValueError, match="Persingkat"):
        narration.mix_voiceover(clip, [(a, 0.0)], tmp_path / "o.mp4")


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_build_longform_real(tmp_path):
    clips = [_make_clip(tmp_path / f"c{i}.mp4", 4) for i in range(3)]
    intro = _make_wav(tmp_path / "i.wav", 2)
    bridges = [_make_wav(tmp_path / f"b{i}.wav", 1) for i in range(2)]
    outro = _make_wav(tmp_path / "o.wav", 2)
    result = longform.build_longform(
        clips, intro=intro, bridges=bridges, outro=outro,
        output=tmp_path / "long.mp4", work_dir=tmp_path / "w",
    )  # fmt: skip
    from autoclip.pipeline import ffmpeg

    info = ffmpeg.probe(result.path)
    assert (info.width, info.height) == (1920, 1080)
    assert abs(info.duration_s - result.duration_s) < 0.5
    assert result.narration_s > 6 and result.original_s > 11
    assert [c.title for c in result.chapters][0] == "Pembuka"
    assert len(result.chapters) == 5


# --- remote access -------------------------------------------------------


def test_pick_tailnet_ip():
    from autoclip.cuan.remote import TailscaleError, pick_tailnet_ip

    assert pick_tailnet_ip("100.101.102.103\n") == "100.101.102.103"
    with pytest.raises(TailscaleError):
        pick_tailnet_ip("192.168.1.5\n")


def test_dotenv_supplies_keys(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AUTOCLIP_GOOGLE_TTS_KEY", raising=False)
    (tmp_path / ".env").write_text('AUTOCLIP_GOOGLE_TTS_KEY="abc123"\nOTHER=x\n')
    assert config.get_secret(config.GOOGLE_TTS_KEY) == "abc123"
    import os

    assert "OTHER" not in os.environ
    monkeypatch.delenv("AUTOCLIP_GOOGLE_TTS_KEY", raising=False)


# --- Claude provider -----------------------------------------------------


def test_anthropic_provider_sends_no_prefill_or_temperature(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from autoclip.providers import DetectionConfig
    from autoclip.providers.anthropic_provider import AnthropicProvider

    captured = {}

    class FakeMessages:
        async def create(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(
                stop_reason="end_turn",
                content=[SimpleNamespace(type="text", text='{"clips": []}')],
            )

    fake = SimpleNamespace(beta=SimpleNamespace(messages=FakeMessages()))
    provider = AnthropicProvider(api_key="k")
    monkeypatch.setattr(provider, "_client", lambda: fake)
    out = asyncio.run(provider._complete("sys", "user", DetectionConfig()))
    assert out == '{"clips": []}'
    assert captured["model"] == "claude-opus-5-5"
    assert "temperature" not in captured
    assert captured["messages"] == [{"role": "user", "content": "user"}]
    assert captured["fallbacks"] == "default"


# --- cloud transcription -------------------------------------------------


def test_transcription_backend_explicit_choice():
    from autoclip.cuan.cloud_asr import backend_name

    s = config.Settings()
    assert backend_name(s) == "local"
    s.cuan.transcription = "google_stt"
    assert backend_name(s) == "google_stt"


def test_words_spread_across_segment():
    from autoclip.cuan.cloud_asr import words_from_segment

    words = words_from_segment("halo semua apa kabar", 10.0, 12.0)
    assert [w.text for w in words] == ["halo", "semua", "apa", "kabar"]
    assert words[0].start == 10.0 and words[-1].end == 12.0
    assert all(a.end <= b.start + 1e-6 for a, b in zip(words, words[1:], strict=False))


def test_clean_segments_fixes_bad_model_output():
    from autoclip.cuan.cloud_asr import clean_segments

    raw = [
        {"start": 5, "end": 4, "text": "terbalik"},
        {"start": "x", "end": 1, "text": "rusak"},
        {"start": 1, "end": 3, "text": "satu"},
        {"start": 2.5, "end": 4, "text": "tumpang tindih"},
        {"start": 290, "end": 400, "text": "lewat batas"},
        {"start": 6, "end": 7, "text": "  "},
    ]
    segs = clean_segments(raw, chunk_len=300)
    assert segs[0] == (1.0, 3.0, "satu")
    assert segs[1][0] == 3.0
    assert all(end <= 300 for _s, end, _t in segs)
    assert all(a[1] <= b[0] for a, b in zip(segs, segs[1:], strict=False))


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_gemini_transcription_chunks_and_offsets(tmp_path):
    import json

    from autoclip.cuan.cloud_asr import transcribe_gemini

    audio = tmp_path / "a.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
         "-i", "sine=frequency=300:duration=320", "-ar", "16000", "-ac", "1", str(audio)],
        check=True,
    )  # fmt: skip
    calls = []

    def fake(data: bytes) -> str:
        calls.append(len(data))
        return json.dumps({"segments": [{"start": 1.0, "end": 3.0, "text": "halo dunia"}]})

    t = transcribe_gemini(audio, config.Settings(), duration_s=320, call=fake)
    assert len(calls) == 2
    assert [w.text for w in t.words] == ["halo", "dunia", "halo", "dunia"]
    assert t.words[2].start == pytest.approx(301.0)
    assert t.segments[1].first_word == 2 and t.segments[1].last_word == 3


def test_gemini_transcription_reports_failure(tmp_path):
    from autoclip.cuan.cloud_asr import transcribe_gemini
    from autoclip.pipeline.transcribe import TranscriptionError

    if not HAS_FFMPEG:
        pytest.skip("ffmpeg not installed")
    audio = _make_wav(tmp_path / "a.wav", 5)

    def broken(_data: bytes) -> str:
        raise RuntimeError("quota")

    with pytest.raises(TranscriptionError, match="bagian 1/1"):
        transcribe_gemini(audio, config.Settings(), duration_s=5, call=broken)


def test_stt_result_parsing():
    from autoclip.cuan.cloud_asr import append_stt_result
    from autoclip.pipeline.transcript import Transcript

    t = Transcript()
    data = {
        "results": [
            {
                "alternatives": [
                    {
                        "transcript": "halo dunia",
                        "words": [
                            {"word": "halo", "startTime": "0.100s", "endTime": "0.500s"},
                            {"word": "dunia", "startTime": "0.500s", "endTime": "1s"},
                        ],
                    }
                ]
            }
        ]
    }
    append_stt_result(t, data, offset=55.0)
    assert t.words[1].end == 56.0 and t.segments[0].start == 55.1


def test_low_memory_warning_only_for_local(monkeypatch):
    from autoclip.cuan import sysinfo

    monkeypatch.setattr(sysinfo, "available_memory_mb", lambda: 800)
    assert "800" in sysinfo.low_memory_warning("local")
    assert sysinfo.low_memory_warning("gemini") is None


# --- API key validation -----------------------------------------------------

GOOD_GOOGLE = "AIza" + "B" * 35


def test_clean_secret_strips_noise():
    assert config.clean_secret(f'  "{GOOD_GOOGLE}"\r\n') == GOOD_GOOGLE
    assert config.clean_secret("﻿" + GOOD_GOOGLE + "​") == GOOD_GOOGLE


def test_secret_problem_flags_bad_pastes():
    aq_key = "AQ." + "Ab1_-" * 10
    assert config.secret_problem("gemini", GOOD_GOOGLE) is None
    assert config.secret_problem("gemini", aq_key) is None
    assert "non-ASCII" in config.secret_problem("gemini", GOOD_GOOGLE + "à")
    assert "spasi" in config.secret_problem("youtube", "AIza abc" + "x" * 30)
    assert "panjangnya" in config.secret_problem("gemini", "x" * 500)
    assert config.secret_problem("anthropic", "sk-ant-" + "a" * 40) is None


def test_secret_warning_is_soft():
    aq_key = "AQ." + "Ab1_-" * 10
    assert config.secret_warning("gemini", aq_key) is None
    assert config.secret_warning("gemini", GOOD_GOOGLE) is None
    assert "tidak dikenal" in config.secret_warning("gemini", "zz" * 20)
    assert "Gemini" in config.secret_warning("google_tts", aq_key)
    assert "sk-ant-" in config.secret_warning("anthropic", "abc" * 10)


def test_mask_secret_hides_middle():
    masked = config.mask_secret(GOOD_GOOGLE)
    assert masked.startswith("AIza…") and "39" in masked and "BBBBBBBB" not in masked


def test_require_secret_raises_for_garbled_key(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOCLIP_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOCLIP_GEMINI_KEY", "salah tempel à" * 13)
    with pytest.raises(config.SecretError, match="set-secret gemini"):
        config.require_secret("gemini")
    monkeypatch.setenv("AUTOCLIP_GEMINI_KEY", f" {GOOD_GOOGLE} ")
    assert config.require_secret("gemini") == GOOD_GOOGLE


def test_set_secret_cli_rejects_garbage(monkeypatch, tmp_path):
    from autoclip.cli import app
    from typer.testing import CliRunner

    monkeypatch.setenv("AUTOCLIP_HOME", str(tmp_path))
    monkeypatch.delenv("AUTOCLIP_GEMINI_KEY", raising=False)
    stored = {}
    monkeypatch.setattr(config, "set_secret", lambda k, v, *a, **kw: stored.setdefault(k, v))
    runner = CliRunner()
    bad = runner.invoke(app, ["config", "set-secret", "gemini"], input="halo à" * 30 + "\n")
    assert bad.exit_code == 1 and "Tidak disimpan" in bad.output and not stored
    aq_key = "AQ." + "Ab1_-" * 10
    ok = runner.invoke(app, ["config", "set-secret", "gemini"], input=f" {aq_key} \n")
    assert ok.exit_code == 0, ok.output
    assert stored["gemini"] == aq_key and "AQ.A…b1_-" in ok.output
    assert "Catatan" not in ok.output


# --- Gemini model ------------------------------------------------------------


def test_retired_gemini_default_is_upgraded(monkeypatch, tmp_path):
    import json

    monkeypatch.setenv("AUTOCLIP_HOME", str(tmp_path))
    from autoclip import paths

    paths.ensure_layout()
    paths.config_path().write_text(
        json.dumps({"providers": {"gemini": {"model": "gemini-2.5-flash"}}}), encoding="utf-8"
    )
    assert config.load().provider("gemini").model == config.GEMINI_DEFAULT_MODEL


def test_mode_model_option_sets_online_model(monkeypatch, tmp_path):
    from autoclip.cli import app
    from typer.testing import CliRunner

    monkeypatch.setenv("AUTOCLIP_HOME", str(tmp_path))
    result = CliRunner().invoke(
        app, ["cuan", "mode", "online", "--llm", "gemini", "--model", "models/gemini-3.8-flash"]
    )
    assert result.exit_code == 0, result.output
    assert config.load().provider("gemini").model == "gemini-3.8-flash"
    assert "gemini-3.8-flash" in result.output


def test_gemini_404_gives_model_hint(tmp_path):
    from autoclip.cuan import cloud_asr
    from autoclip.pipeline.transcribe import TranscriptionError

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"")
    calls = []

    def call(data):
        calls.append(1)
        raise RuntimeError("404 NOT_FOUND. models/x is no longer available to new users")

    settings = config.Settings()
    original = cloud_asr.cut_chunk

    def fake_cut(audio, start, length, out, codec):
        out.write_bytes(b"x")
        return out

    cloud_asr.cut_chunk = fake_cut
    try:
        with pytest.raises(TranscriptionError, match="--model"):
            cloud_asr.transcribe_gemini(audio, settings, duration_s=10, call=call)
    finally:
        cloud_asr.cut_chunk = original
    assert len(calls) == 1


# --- Retry / fallback / chunk cache -----------------------------------------


@pytest.fixture
def no_wait(monkeypatch):
    from autoclip import retry

    waits: list[float] = []
    monkeypatch.setattr(retry, "sleep", waits.append)
    return waits


class _ApiError(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(f"{code} {msg}")
        self.code = code


def test_is_transient_classifies_errors():
    from autoclip.retry import is_transient

    assert is_transient(_ApiError(503, "UNAVAILABLE high demand"))
    assert is_transient(_ApiError(429, "RESOURCE_EXHAUSTED"))
    assert is_transient(RuntimeError("503 UNAVAILABLE. {'error': ...}"))
    assert not is_transient(_ApiError(404, "NOT_FOUND"))
    assert not is_transient(RuntimeError("400 INVALID_ARGUMENT"))
    assert not is_transient(ValueError("bad json"))


def test_call_with_retry_backs_off_then_succeeds(no_wait):
    from autoclip.retry import call_with_retry

    attempts = []

    def flaky():
        attempts.append(1)
        if len(attempts) < 3:
            raise _ApiError(503, "UNAVAILABLE")
        return "ok"

    assert call_with_retry(flaky) == "ok"
    assert len(attempts) == 3 and len(no_wait) == 2 and no_wait[1] > no_wait[0] * 1.1


def test_call_with_retry_does_not_retry_permanent(no_wait):
    from autoclip.retry import call_with_retry

    with pytest.raises(_ApiError):
        call_with_retry(lambda: (_ for _ in ()).throw(_ApiError(404, "NOT_FOUND")))
    assert no_wait == []


def test_fallback_model_used_after_retries(no_wait):
    from autoclip.retry import ATTEMPTS, call_with_fallback

    seen = []

    def make(model):
        def go():
            seen.append(model)
            if model == "main":
                raise _ApiError(503, "UNAVAILABLE")
            return model

        return go

    assert call_with_fallback(make, ["main", "backup"]) == "backup"
    assert seen.count("main") == ATTEMPTS and seen[-1] == "backup"


def _fake_cut(monkeypatch):
    from autoclip.cuan import cloud_asr

    def fake_cut(audio, start, length, out, codec):
        out.write_bytes(b"x")
        return out

    monkeypatch.setattr(cloud_asr, "cut_chunk", fake_cut)


def test_gemini_chunk_retries_and_caches(monkeypatch, tmp_path, no_wait):
    import json

    from autoclip.cuan import cloud_asr
    from autoclip.pipeline.transcribe import TranscriptionError

    _fake_cut(monkeypatch)
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"")
    ok = json.dumps({"segments": [{"start": 1.0, "end": 3.0, "text": "halo dunia"}]})
    calls = []

    def second_chunk_down(data):
        calls.append(1)
        if len(calls) > 1:
            raise _ApiError(503, "UNAVAILABLE high demand")
        return ok

    with pytest.raises(TranscriptionError, match="(?s)bagian 2/2.*sibuk"):
        cloud_asr.transcribe_gemini(
            audio, config.Settings(), duration_s=320, call=second_chunk_down
        )
    assert len(calls) == 1 + 5  # chunk 1 once, chunk 2 five times
    assert len(list(cloud_asr._cache_dir(audio).glob("*.json"))) == 1  # only the good chunk

    calls.clear()
    t = cloud_asr.transcribe_gemini(
        audio, config.Settings(), duration_s=320, call=lambda d: calls.append(1) or ok
    )
    assert len(calls) == 1  # chunk 1 came from the cache
    assert len(t.words) == 4


def test_highlights_fail_loudly_when_every_window_fails():
    import asyncio

    from autoclip.pipeline import highlights
    from autoclip.pipeline.transcript import Segment, Transcript, Word

    words = [Word(text=f"w{i}", start=i * 0.5, end=i * 0.5 + 0.4) for i in range(40)]
    t = Transcript(
        language="id",
        model="x",
        source="x",
        words=words,
        segments=[Segment(text="x", start=0, end=20, first_word=0, last_word=39)],
    )

    class Down:
        name = "gemini"

        async def detect_highlights(self, window, cfg):
            raise RuntimeError("503 UNAVAILABLE")

    from autoclip.providers.base import DetectionConfig

    with pytest.raises(highlights.HighlightError, match="Every transcript window failed"):
        asyncio.run(highlights.detect(t, Down(), DetectionConfig(), job_id="j"))


def test_transcription_auto_means_local():
    from autoclip.cuan.cloud_asr import backend_name

    s = config.Settings()
    s.cuan.mode = "online"
    assert backend_name(s) == "local"
    s.cuan.transcription = "gemini"
    assert backend_name(s) == "gemini"


def test_parse_segments_salvages_broken_json():
    from autoclip.cuan.cloud_asr import parse_segments_reply

    broken = (
        '{"segments": [{"start": 0.0, "end": 2.5, "text": "halo semua"}, '
        '{"start": 2.5, "end": 4.0, "text": "dia bilang "oke" lalu pergi"}, '
        '{"start": 4.0, "end": 5'
    )
    segs = parse_segments_reply(broken)
    assert [s["text"] for s in segs] == ["halo semua", 'dia bilang "oke" lalu pergi']
    with pytest.raises(ValueError):
        parse_segments_reply("bukan json")


def test_gemini_chunk_retries_on_bad_json(monkeypatch, tmp_path, no_wait):
    import json

    from autoclip.cuan import cloud_asr

    _fake_cut(monkeypatch)
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"1")
    replies = iter(["{not json", json.dumps({"segments": [{"start": 0, "end": 1, "text": "ya"}]})])
    t = cloud_asr.transcribe_gemini(
        audio, config.Settings(), duration_s=5, call=lambda d: next(replies)
    )
    assert [w.text for w in t.words] == ["ya"]


def test_heartbeat_logs_while_waiting(monkeypatch, caplog):
    import time

    from autoclip import retry

    monkeypatch.setattr(retry, "HEARTBEAT_S", 0.05)
    with caplog.at_level("WARNING"), retry.heartbeat("Gemini uji"):
        time.sleep(0.2)
    assert "masih menunggu" in caplog.text


def test_timeout_errors_are_transient():
    import httpx
    from autoclip.retry import is_transient

    assert is_transient(httpx.ReadTimeout("read timed out"))


def test_indonesian_is_the_default_language(tmp_path, monkeypatch):
    import json

    from autoclip import paths
    from autoclip.providers import detection_config
    from autoclip.providers.base import render_window_prompt

    assert config.Settings().whisper.language == "id"
    paths.ensure_layout()
    paths.config_path().write_text(json.dumps({"whisper": {"language": ""}}), encoding="utf-8")
    s = config.load()
    assert s.whisper.language == "id"

    class W:
        first_word, last_word, speakers, text = 0, 1, [], "[0]halo [1]semua"

    prompt = render_window_prompt(W(), detection_config(s))
    assert "Write `title` and `reason` in Indonesian" in prompt


def test_stretched_gemini_timestamps_are_rescaled():
    from autoclip.cuan.cloud_asr import clean_segments

    raw = [
        {"start": 0.0, "end": 10.0, "text": "awal"},
        {"start": 262.0, "end": 270.0, "text": "tengah"},
        {"start": 430.0, "end": 435.0, "text": "akhir"},
    ]
    segs = clean_segments(raw, 300.0)
    assert segs[1][0] == pytest.approx(262 * 300 / 435)
    assert segs[-1][1] == pytest.approx(300.0)
    assert clean_segments([{"start": 1, "end": 2, "text": "ok"}], 300.0) == [(1.0, 2.0, "ok")]


def test_copied_prompt_example_is_blanked():
    from autoclip.providers.base import EXAMPLE_REASONS, EXAMPLE_TITLES, _is_example_text

    assert _is_example_text(
        "Contrarian opener, names the specific failure point, closes on a quotable rule.",
        EXAMPLE_REASONS,
    )
    assert _is_example_text("why most agencies die at 10 clients", EXAMPLE_TITLES)
    assert _is_example_text("<title>", EXAMPLE_TITLES)
    assert not _is_example_text("Rahasia warung kopi bertahan 20 tahun", EXAMPLE_TITLES)


def test_end_snaps_to_pause_without_punctuation():
    from autoclip.pipeline import boundaries
    from autoclip.pipeline.transcript import Transcript, Word

    words, t = [], 0.0
    for i in range(40):
        words.append(Word(text=f"kata{i}", start=t, end=t + 0.3))
        t += 0.35 + (1.0 if i == 24 else 0.0)  # a long pause after word 24
    tr = Transcript(language="id", model="x", source="x", words=words, segments=[])
    assert boundaries.snap_end_to_sentence(tr, 20) == 24
    assert boundaries.snap_start_to_sentence(tr, 28) == 25


def test_ollama_gets_the_short_prompt():
    import asyncio

    from autoclip.pipeline import highlights
    from autoclip.pipeline.transcript import Segment, Transcript, Word
    from autoclip.providers.base import ClipCandidates, DetectionConfig

    words = [Word(text=f"w{i}.", start=i * 0.5, end=i * 0.5 + 0.4) for i in range(80)]
    t = Transcript(
        language="id",
        model="x",
        source="x",
        words=words,
        segments=[Segment(text="x", start=0, end=40, first_word=0, last_word=79)],
    )
    seen = []

    class Small:
        name = "ollama"

        async def detect_highlights(self, window, cfg):
            seen.append(cfg.prompt_version)
            return ClipCandidates(clips=[])

    with pytest.raises(highlights.HighlightError):
        asyncio.run(highlights.detect(t, Small(), DetectionConfig(), job_id="j"))
    assert seen and set(seen) == {"highlight_small_v1"}
