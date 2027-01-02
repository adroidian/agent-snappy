#!/usr/bin/env python3
"""Offline Whisper-base STT worker on hosted Sprite."""
import io
import os
import json
import sys
from pathlib import Path

def _resolve_model_dir() -> Path:
    candidates = [
        os.environ.get("SNAPPY_STT_MODEL_DIR", "").strip(),
        "/home/sprite/workshop/voice/models/faster-whisper-base",
        "/home/sprite/workshop/voice/models/models--Systran--faster-whisper-base/snapshots/ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
    ]
    for c in candidates:
        if c and Path(c).is_dir():
            return Path(c)
    return Path(candidates[0] or candidates[1])


MODEL_DIR = _resolve_model_dir()
MIME_FMT = {
    "audio/webm": "matroska",
    "audio/ogg": "ogg",
    "audio/mp4": "mov",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
}

def decode_pcm(raw: bytes, mime: str):
    import av
    import numpy as np
    base_mime = mime.split(";")[0].strip().lower()
    fmt = MIME_FMT.get(base_mime)
    rs = av.AudioResampler(format="s16", layout="mono", rate=16000)
    chunks = []
    open_kwargs = {"mode": "r"}
    if fmt:
        open_kwargs["format"] = fmt
    with av.open(io.BytesIO(raw), **open_kwargs) as container:
        for frame in container.decode(audio=0):
            for out in rs.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1).copy())
        for out in rs.resample(None):
            chunks.append(out.to_ndarray().reshape(-1).copy())
    if not chunks:
        raise ValueError("No audio frames decoded")
    data = np.concatenate(chunks).astype(np.float32) / 32768.0
    if len(data) < 800:
        raise ValueError("Audio too short")
    return data

def main():
    audio_path = Path(sys.argv[1])
    mime = sys.argv[2] if len(sys.argv) > 2 else "audio/webm"
    raw = audio_path.read_bytes()
    pcm = decode_pcm(raw, mime)
    from faster_whisper import WhisperModel
    model = WhisperModel(str(MODEL_DIR), device="cpu", compute_type="int8", cpu_threads=2, local_files_only=True)
    segments, info = model.transcribe(pcm, language="en", beam_size=5, vad_filter=False)
    text = " ".join(s.text.strip() for s in segments).strip()
    print(json.dumps({
        "ok": True,
        "text": text,
        "duration_s": round(len(pcm) / 16000.0, 2),
        "model": "Systran/faster-whisper-base",
    }))

if __name__ == "__main__":
    main()
