"""Durable local WAV bundles, atomically published with an input fingerprint."""

import hashlib
import json
import os
import re
import shutil
import tempfile
import wave
from pathlib import Path

from app.features.message_audio_summary.schemas import AudioChunk
from app.features.message_audio_summary.tts_client import TtsError


def synthesis_fingerprint(text: str, options: dict) -> str:
    payload = json.dumps([text, options], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


class AudioStorage:
    def __init__(self, root: str | Path, max_bytes: int = 64 * 1024 * 1024):
        self.root = Path(root).resolve()
        self.max_bytes = max_bytes

    def _bundle(self, audio_ref: str, index: int) -> Path:
        if not re.fullmatch(r"audio-[a-f0-9]{32}", audio_ref) or index < 0:
            raise ValueError("invalid internal audio identity")
        return self.root / audio_ref / f"{index:06d}"

    def download_path(self, audio_ref: str, index: int, size_bytes: int) -> Path:
        path = (self._bundle(audio_ref, index) / "audio.wav").resolve()
        if not path.is_relative_to(self.root):
            raise OSError("audio path escapes storage root")
        if not path.is_file() or path.stat().st_size != size_bytes:
            raise OSError("stored audio unavailable or size mismatch")
        return path

    def _inspect(self, path: Path) -> tuple[int, int]:
        size = path.stat().st_size
        if size > self.max_bytes:
            raise TtsError("TTS_RESPONSE_TOO_LARGE")
        try:
            with wave.open(str(path), "rb") as wav:
                frames, rate = wav.getnframes(), wav.getframerate()
                frame_bytes = wav.getnchannels() * wav.getsampwidth()
                if frames <= 0 or rate <= 0 or wav.getnchannels() not in {1, 2}:
                    raise ValueError("empty or unsupported WAV")
                # A valid header alone does not prove a complete response body.
                if frames * frame_bytes > self.max_bytes:
                    raise ValueError("invalid WAV size")
                if len(wav.readframes(frames)) != frames * frame_bytes:
                    raise ValueError("truncated WAV")
                return max(1, round(frames * 1000 / rate)), size
        except (wave.Error, EOFError, ValueError):
            raise TtsError("TTS_INVALID_AUDIO") from None

    def existing(
        self, audio_ref: str, index: int, fingerprint: str
    ) -> AudioChunk | None:
        bundle = self._bundle(audio_ref, index)
        if not bundle.exists():
            return None
        manifest = json.loads((bundle / "manifest.json").read_text())
        if manifest["fingerprint"] != fingerprint:
            raise TtsError("TTS_STORED_INPUT_CONFLICT")
        chunk = AudioChunk.model_validate(manifest["chunk"])
        duration, size = self._inspect(bundle / "audio.wav")
        if (
            chunk.chunkIndex != index
            or chunk.chunkRef != f"{audio_ref}/{index:06d}/audio.wav"
            or chunk.durationMs != duration
            or chunk.sizeBytes != size
            or manifest["sha256"]
            != hashlib.sha256((bundle / "audio.wav").read_bytes()).hexdigest()
        ):
            raise TtsError("TTS_STORED_AUDIO_CONFLICT")
        return chunk

    def obtain(
        self, audio_ref: str, index: int, fingerprint: str, expires_at: str, produce
    ) -> tuple[AudioChunk, bool]:
        existing = self.existing(audio_ref, index, fingerprint)
        if existing:
            return existing, True
        bundle = self._bundle(audio_ref, index)
        bundle.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=".pending-", dir=bundle.parent))
        try:
            target = temporary / "audio.wav"
            produce(target)
            duration, size = self._inspect(target)
            chunk = AudioChunk(
                chunkIndex=index,
                chunkRef=f"{audio_ref}/{index:06d}/audio.wav",
                durationMs=duration,
                sizeBytes=size,
                expiresAt=expires_at,
            )
            manifest = {
                "fingerprint": fingerprint,
                "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                "chunk": chunk.model_dump(mode="json"),
            }
            (temporary / "manifest.json").write_text(json.dumps(manifest))
            for path in (target, temporary / "manifest.json"):
                with path.open("rb") as file:
                    os.fsync(file.fileno())
            # Both WAV and metadata appear together; never overwrite a bundle.
            os.rename(temporary, bundle)
            directory_fd = os.open(bundle.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            return chunk, False
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
