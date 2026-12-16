"""100% local offline Neural JARVIS Voice Synthesis via kokoro-onnx (zero cloud calls)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import re
import urllib.request
import wave
from collections import OrderedDict
from pathlib import Path
from typing import Any

import numpy as np

MODEL_URL = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/"
    "model-files-v1.0/kokoro-v1.0.onnx"
)
VOICES_URL = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin"
)

CURATED_VOICES: list[dict[str, str]] = [
    {"id": "bm_george", "label": "JARVIS — George (British Male · Local Neural)"},
    {"id": "bm_daniel", "label": "Daniel (British Male · Crisp Local Neural)"},
    {"id": "bm_lewis", "label": "Lewis (British Male · Deep Local Neural)"},
    {"id": "bm_fable", "label": "Fable (British Male · Expressive Local Neural)"},
    {"id": "bf_emma", "label": "FRIDAY — Emma (British Female · Local Neural)"},
    {"id": "bf_isabella", "label": "Isabella (British Female · Warm Local Neural)"},
    {"id": "am_michael", "label": "Michael (US Male · Natural Local Neural)"},
    {"id": "am_adam", "label": "Adam (US Male · Deep Local Neural)"},
    {"id": "af_heart", "label": "Heart (US Female · Expressive Local Neural)"},
]

VALID_VOICE_IDS = {v["id"] for v in CURATED_VOICES}
DEFAULT_VOICE = "bm_george"
_MAX_CACHE = 40


def default_model_dir() -> Path:
    env_dir = os.environ.get("FUGUE_KOKORO_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".cache" / "fugue" / "kokoro").resolve()


def clean_speech_text(markdown: str) -> str:
    """Strip Markdown formatting so local neural TTS reads smoothly."""
    cleaned = re.sub(r"```[\s\S]*?```", " Code block omitted. ", markdown)
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"[#>*_~|]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:900]


def _encode_wav(samples: Any, sample_rate: int) -> bytes:
    """Encode float32 PCM samples [-1, 1] into standard 16-bit mono WAV bytes."""
    arr = np.asarray(samples, dtype=np.float32)
    clipped = np.clip(arr, -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


def _lang_for_voice(voice_id: str) -> str:
    return "en-gb" if voice_id.startswith("b") else "en-us"


class VoiceService:
    """Local offline Kokoro-82M ONNX neural TTS with lazy initialization and LRU audio cache."""

    def __init__(self, model_dir: Path | None = None) -> None:
        self._model_dir = (model_dir or default_model_dir()).expanduser().resolve()
        self._kokoro: Any | None = None
        self._load_lock = asyncio.Lock()
        self._synth_lock = asyncio.Lock()
        self._cache: OrderedDict[str, bytes] = OrderedDict()

    @property
    def model_path(self) -> Path:
        return self._model_dir / "kokoro-v1.0.onnx"

    @property
    def voices_path(self) -> Path:
        return self._model_dir / "voices-v1.0.bin"

    def status(self) -> dict[str, Any]:
        return {
            "engine": "kokoro-onnx",
            "offline": True,
            "model_dir": str(self._model_dir),
            "model_ready": self.model_path.is_file() and self.voices_path.is_file(),
            "loaded": self._kokoro is not None,
            "default_voice": DEFAULT_VOICE,
        }

    @staticmethod
    def list_voices() -> list[dict[str, str]]:
        return list(CURATED_VOICES)

    async def synthesize(
        self,
        text: str,
        *,
        voice: str = "",
        rate: float = 1.04,
        pitch: float = 0.95,
    ) -> bytes:
        del pitch  # Kokoro-ONNX exposes speed directly; voice embedding carries natural timbre.
        spoken = clean_speech_text(text)
        if not spoken:
            return b""
        chosen = voice.strip() if voice.strip() in VALID_VOICE_IDS else DEFAULT_VOICE
        speed = round(max(0.65, min(1.5, rate)), 2)
        lang = _lang_for_voice(chosen)
        cache_key = hashlib.sha256(f"{chosen}|{speed}|{spoken}".encode()).hexdigest()

        cached = self._cache.get(cache_key)
        if cached is not None:
            self._cache.move_to_end(cache_key)
            return cached

        kokoro = await self._ensure_loaded()
        async with self._synth_lock:
            samples, sample_rate = await asyncio.to_thread(
                kokoro.create, spoken, voice=chosen, speed=speed, lang=lang
            )
            wav_bytes = await asyncio.to_thread(_encode_wav, samples, int(sample_rate))

        if wav_bytes:
            self._cache[cache_key] = wav_bytes
            if len(self._cache) > _MAX_CACHE:
                self._cache.popitem(last=False)
        return wav_bytes

    async def _ensure_loaded(self) -> Any:
        if self._kokoro is not None:
            return self._kokoro
        async with self._load_lock:
            if self._kokoro is not None:
                return self._kokoro
            await asyncio.to_thread(self._ensure_files_sync)
            self._kokoro = await asyncio.to_thread(self._load_kokoro_sync)
            return self._kokoro

    def _ensure_files_sync(self) -> None:
        self._model_dir.mkdir(parents=True, exist_ok=True)
        for target, url in ((self.voices_path, VOICES_URL), (self.model_path, MODEL_URL)):
            if target.is_file() and target.stat().st_size > 1024:
                continue
            tmp = target.with_suffix(target.suffix + ".part")
            urllib.request.urlretrieve(url, tmp)
            tmp.replace(target)

    def _load_kokoro_sync(self) -> Any:
        from kokoro_onnx import Kokoro

        return Kokoro(str(self.model_path), str(self.voices_path))


DEFAULT_WHISPER_MODEL = "base.en"
_DOMAIN_PROMPT = (
    "Fugue, Bojan, GitHub, pull request, worktree, ticket, orchestrator, "
    "M analysis, batch run, unit, status, decisions, repositories, projects."
)


def default_whisper_dir() -> Path:
    env_dir = os.environ.get("FUGUE_WHISPER_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".cache" / "fugue" / "whisper").resolve()


class SpeechToTextService:
    """100% local offline Speech-to-Text via faster-whisper (CTranslate2 int8 on CPU)."""

    def __init__(self, model_name: str | None = None, model_dir: Path | None = None) -> None:
        self._model_name = model_name or os.environ.get(
            "FUGUE_WHISPER_MODEL", DEFAULT_WHISPER_MODEL
        )
        self._model_dir = (model_dir or default_whisper_dir()).expanduser().resolve()
        self._model: Any | None = None
        self._load_lock = asyncio.Lock()
        self._transcribe_lock = asyncio.Lock()

    def status(self) -> dict[str, Any]:
        return {
            "engine": "faster-whisper",
            "offline": True,
            "model": self._model_name,
            "model_dir": str(self._model_dir),
            "loaded": self._model is not None,
        }

    async def transcribe(self, audio_bytes: bytes) -> dict[str, Any]:
        if not audio_bytes:
            return {"text": "", "duration": 0.0, "engine": "faster-whisper"}
        model = await self._ensure_loaded()
        async with self._transcribe_lock:
            return await asyncio.to_thread(self._transcribe_sync, model, audio_bytes)

    async def _ensure_loaded(self) -> Any:
        if self._model is not None:
            return self._model
        async with self._load_lock:
            if self._model is not None:
                return self._model
            self._model = await asyncio.to_thread(self._load_sync)
            return self._model

    def _load_sync(self) -> Any:
        from faster_whisper import WhisperModel  # type: ignore[import-untyped]

        self._model_dir.mkdir(parents=True, exist_ok=True)
        return WhisperModel(
            self._model_name,
            device="cpu",
            compute_type="int8",
            download_root=str(self._model_dir),
        )

    @staticmethod
    def _decode_audio_16k(audio_bytes: bytes) -> Any:
        """Decode webm/ogg/mp4/wav bytes to 16kHz mono float32 PCM using PyAV."""
        import av

        resampler = av.AudioResampler(format="fltp", layout="mono", rate=16000)
        chunks: list[Any] = []
        with av.open(io.BytesIO(audio_bytes), mode="r") as container:
            for frame in container.decode(audio=0):
                for resampled in resampler.resample(frame):
                    chunks.append(resampled.to_ndarray().reshape(-1))
        for resampled in resampler.resample(None):
            chunks.append(resampled.to_ndarray().reshape(-1))
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(chunks).astype(np.float32, copy=False)

    @classmethod
    def _transcribe_sync(cls, model: Any, audio_bytes: bytes) -> dict[str, Any]:
        pcm = cls._decode_audio_16k(audio_bytes)
        if pcm.size == 0:
            return {"text": "", "duration": 0.0, "engine": "faster-whisper"}
        segments, info = model.transcribe(
            pcm,
            language="en",
            beam_size=1,
            vad_filter=True,
            initial_prompt=_DOMAIN_PROMPT,
        )
        parts = [str(seg.text).strip() for seg in segments if str(seg.text).strip()]
        text = " ".join(parts).strip()
        duration = float(getattr(info, "duration", 0.0) or 0.0)
        return {"text": text, "duration": round(duration, 2), "engine": "faster-whisper"}
