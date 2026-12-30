"""自动配音测试：音色分配、自供音频优先、合成落盘（mock 合成器）。"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline import tts


DATA = {"characters": [
    {"name": "跳跳", "desc": "狸花猫", "voice": ""},
    {"name": "花姐", "desc": "三花猫", "voice": "zh-CN-XiaoyiNeural"},
    {"name": "云团", "desc": "长毛猫", "voice": "assets/voice_云团.wav"},
]}
SHOT = {"id": "S01", "dialogue": "就吃一口。", "speaker": "跳跳"}


class VoiceForTest(unittest.TestCase):
    def test_pool_by_character_order(self):
        self.assertEqual(tts.voice_for(DATA, SHOT, {}), tts.EDGE_VOICES[0])

    def test_explicit_voice_id_wins(self):
        shot = dict(SHOT, speaker="花姐")
        self.assertEqual(tts.voice_for(DATA, shot, {}), "zh-CN-XiaoyiNeural")

    def test_ref_wav_path_falls_back_to_pool(self):
        shot = dict(SHOT, speaker="云团")
        self.assertEqual(tts.voice_for(DATA, shot, {}), tts.EDGE_VOICES[2])

    def test_unknown_speaker_uses_default(self):
        shot = dict(SHOT, speaker="旁白")
        self.assertEqual(tts.voice_for(DATA, shot, {}), tts.EDGE_VOICES[0])


class EnsureAudioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pdir = Path(self.tmp.name)
        (self.pdir / "assets").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_existing_audio_never_overwritten(self):
        p = self.pdir / "assets" / "S01_audio.wav"
        p.write_bytes(b"mine")
        with mock.patch.object(tts, "synthesize") as synth:
            got = tts.ensure_shot_audio(self.pdir, DATA, SHOT, {})
        self.assertEqual(got, p)
        synth.assert_not_called()

    def test_auto_synthesizes_when_missing(self):
        def fake_synth(text, voice, config, out_mp3):
            out_mp3.parent.mkdir(parents=True, exist_ok=True)
            out_mp3.write_bytes(b"fake-mp3")
            return out_mp3
        with mock.patch.object(tts, "synthesize", side_effect=fake_synth), \
                mock.patch.object(tts, "_to_wav", side_effect=lambda c, p: p):
            got = tts.ensure_shot_audio(self.pdir, DATA, SHOT, {})
        self.assertEqual(got.name, "S01_audio.mp3")
        self.assertTrue(got.is_file())

    def test_auto_off_raises(self):
        cfg = {"tts": {"auto": False}}
        with self.assertRaises(tts.TTSError):
            tts.ensure_shot_audio(self.pdir, DATA, SHOT, cfg)

    def test_empty_dialogue_raises(self):
        with self.assertRaises(tts.TTSError):
            tts.ensure_shot_audio(self.pdir, DATA, dict(SHOT, dialogue=""), {})

    def test_openai_without_key_raises(self):
        cfg = {"tts": {"provider": "openai", "api_key": ""}}
        with self.assertRaises(tts.TTSError):
            tts.synthesize("你好", "alloy", cfg, self.pdir / "x.mp3")


if __name__ == "__main__":
    unittest.main()
