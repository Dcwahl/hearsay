"""Audio I/O helpers: decode anything to 16 kHz mono float32, trim silence, write WAV."""

import io
import wave

import miniaudio
import numpy as np

SR = 16000


def decode(data: bytes) -> np.ndarray:
    """Decode WAV/MP3/FLAC/OGG bytes to 16 kHz mono float32 in [-1, 1]."""
    try:
        d = miniaudio.decode(data, output_format=miniaudio.SampleFormat.FLOAT32, nchannels=1, sample_rate=SR)
        return np.frombuffer(d.samples, dtype=np.float32).copy()
    except miniaudio.DecodeError:
        # Fall back to the stdlib for odd-but-valid PCM WAV headers.
        with wave.open(io.BytesIO(data)) as w:
            sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
            raw = w.readframes(w.getnframes())
        if sw != 2:
            raise ValueError(f"unsupported WAV sample width {sw}")
        x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
        if ch > 1:
            x = x.reshape(-1, ch).mean(1)
        if sr != SR:
            from scipy.signal import resample_poly

            g = np.gcd(sr, SR)
            x = resample_poly(x, SR // g, sr // g).astype(np.float32)
        return x


def to_wav_bytes(x: np.ndarray, sr: int = SR) -> bytes:
    pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def write_wav(path, x: np.ndarray, sr: int = SR) -> None:
    with open(path, "wb") as f:
        f.write(to_wav_bytes(x, sr))


def trim_silence(x: np.ndarray, sr: int = SR, pad_ms: int = 100, rel_db: float = 35.0, floor_db: float = -50.0):
    """Cut leading/trailing silence, keeping `pad_ms` of padding on each side.

    Speech = 10 ms frames whose RMS is within `rel_db` of the loudest frame (and above
    `floor_db`). Returns (trimmed_audio, offset_samples) so callers can map times back.
    """
    hop = sr // 100
    n = len(x) // hop
    if n < 3:
        return x, 0
    frames = x[: n * hop].reshape(n, hop)
    db = 20 * np.log10(np.sqrt((frames**2).mean(1)) + 1e-9)
    thresh = max(db.max() - rel_db, floor_db)
    loud = np.flatnonzero(db > thresh)
    if len(loud) == 0:
        return x, 0
    pad = pad_ms * sr // 1000
    start = max(0, loud[0] * hop - pad)
    end = min(len(x), (loud[-1] + 1) * hop + pad)
    return x[start:end], start


def peak_dbfs(x: np.ndarray) -> float:
    return float(20 * np.log10(np.abs(x).max() + 1e-9)) if len(x) else -120.0
