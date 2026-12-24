"""The no-key TTS fallback remains usable when Russian Edge voices fail."""

import sys
from types import SimpleNamespace

from app.services import tts


async def test_edge_uses_multilingual_fallback_after_russian_voice_fails(monkeypatch, tmp_path):
    tried = []

    class Communicate:
        def __init__(self, _text, voice):
            self.voice = voice
            tried.append(voice)

        async def save(self, filename):
            if self.voice.startswith("ru-RU-"):
                raise RuntimeError("No audio was received")
            from pathlib import Path
            Path(filename).write_bytes(b"ID3test")

    monkeypatch.setitem(sys.modules, "edge_tts", SimpleNamespace(Communicate=Communicate))
    output = tmp_path / "voice.mp3"
    assert await tts._edge("Проверка", "ru-RU-DmitryNeural", output) == output
    assert output.read_bytes() == b"ID3test"
    assert tried == ["ru-RU-DmitryNeural", "ru-RU-DmitryNeural", "en-US-AndrewMultilingualNeural"]
