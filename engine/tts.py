"""Reference audio: free edge-tts voices -> 16 kHz mono PCM WAV, cached on disk.

cache/tts/<key>.wav    trimmed reference audio
cache/tts/<key>.json   {lang, text, voice, rate, duration_ms}
cache/voices/<voice>.json   the TTS voice's own pitch baseline (from a neutral
                            calibration sentence), so reference F0 is normalised
                            exactly like the learner's calibrated F0.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import numpy as np

from . import audio as A
from . import pitch

VOICES = {
    "pt-br": {"male": "pt-BR-AntonioNeural", "female": "pt-BR-FranciscaNeural"},
    "cmn": {"male": "zh-CN-YunxiNeural", "female": "zh-CN-XiaoxiaoNeural",
            # extra characters for scene Cards (names listed in scene.VOICES)
            "female2": "zh-CN-XiaoyiNeural", "male2": "zh-CN-YunjianNeural", "male3": "zh-CN-YunyangNeural",
            "child": "zh-CN-YunxiaNeural"},
}
SLOW_RATE = "-25%"
CALIBRATION_TEXT = {
    "pt-br": "Eu moro numa cidade grande e gosto de caminhar pela manhã, antes do trabalho.",
    "cmn": "我们今天下午三点在学校门口见面，然后一起去图书馆看书。",
}


LOCALE = {"pt-br": "pt-BR-", "cmn": "zh-CN-"}


def voice_name(lang: str, voice: str) -> str:
    """'male' / 'female' -> the default voice; a full edge-tts name of the right locale is used as-is."""
    v = VOICES[lang]
    if voice in v:
        return v[voice]
    if voice.startswith(LOCALE[lang]) and voice.endswith("Neural"):
        return voice
    return v["female"]


class TTSCache:
    def __init__(self, root: Path):
        self.dir = Path(root) / "tts"
        self.vdir = Path(root) / "voices"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.vdir.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, asyncio.Lock] = {}

    @staticmethod
    def key(lang: str, text: str, voice: str, slow: bool) -> str:
        return hashlib.sha1(f"{lang}|{voice}|{int(slow)}|{text.strip()}".encode()).hexdigest()[:16]

    def paths(self, key: str):
        return self.dir / f"{key}.wav", self.dir / f"{key}.json"

    def cached(self, lang, text, voice="female", slow=False) -> dict | None:
        vn = voice_name(lang, voice)
        k = self.key(lang, text, vn, slow)
        wav, meta = self.paths(k)
        if wav.exists() and meta.exists():
            return json.loads(meta.read_text())
        return None

    async def get(self, lang: str, text: str, voice: str = "female", slow: bool = False) -> dict:
        vn = voice_name(lang, voice)
        k = self.key(lang, text, vn, slow)
        wav, meta = self.paths(k)
        lock = self._locks.setdefault(k, asyncio.Lock())
        async with lock:
            if wav.exists() and meta.exists():
                return json.loads(meta.read_text())
            x = await synthesize(text, vn, SLOW_RATE if slow else "+0%")
            x, _ = A.trim_silence(x, pad_ms=120)
            A.write_wav(wav, x)
            info = {"key": k, "lang": lang, "text": text.strip(), "voice": vn, "voice_kind": voice, "slow": slow,
                    "duration_ms": round(len(x) / A.SR * 1000), "wav": str(wav)}
            meta.write_text(json.dumps(info, ensure_ascii=False, indent=1))
            return info

    def load(self, key: str) -> np.ndarray:
        return A.decode(self.paths(key)[0].read_bytes())

    async def voice_baseline(self, lang: str, voice: str = "female") -> dict:
        """Pitch stats of the TTS voice itself (its 'calibration take')."""
        vn = voice_name(lang, voice)
        p = self.vdir / f"{vn}.json"
        if p.exists():
            return json.loads(p.read_text())
        info = await self.get(lang, CALIBRATION_TEXT[lang], voice)
        _, f0 = pitch.extract_f0(self.load(info["key"]))
        stats = pitch.speaker_stats(f0) or {"baseline_hz": 200.0, "pitch_span_st": pitch.DEFAULT_SPAN_ST}
        stats["voice"] = vn
        p.write_text(json.dumps(stats, indent=1))
        return stats


async def synthesize(text: str, voice: str, rate: str = "+0%", retries: int = 2) -> np.ndarray:
    import edge_tts

    err = None
    for attempt in range(retries + 1):
        try:
            buf = bytearray()
            async for ch in edge_tts.Communicate(text, voice, rate=rate).stream():
                if ch["type"] == "audio":
                    buf += ch["data"]
            if not buf:
                raise RuntimeError("edge-tts returned no audio")
            return A.decode(bytes(buf))
        except Exception as e:  # noqa: BLE001 - network hiccups: retry, then surface
            err = e
            await asyncio.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"edge-tts failed for voice {voice}: {err}")
