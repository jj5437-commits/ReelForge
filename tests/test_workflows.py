"""工作流模板与调度展开逻辑测试（不连任何 GPU 服务）。"""
import json
import unittest
from pathlib import Path

from pipeline.comfy_client import fill_workflow
from pipeline.runner import (expand_infinitetalk, h3_reference_variant,
                             infinitetalk_frames, load_template, seg_lens)

CFG = {"workflows_dir": str(Path(__file__).resolve().parent.parent / "workflows")}


class TestSegLens(unittest.TestCase):
    def test_single_segment(self):
        self.assertEqual(seg_lens(77), [77])
        self.assertEqual(seg_lens(81), [81])

    def test_multi_segment(self):
        self.assertEqual(seg_lens(153), [81, 81])
        self.assertEqual(seg_lens(253), [81, 81, 81, 37])

    def test_frames_pad_4n_plus_1(self):
        for dur in (3, 5, 6, 8, 10):
            frames = infinitetalk_frames(dur)
            self.assertEqual(seg_lens(frames)[-1] % 4, 1, f"dur={dur}")
            self.assertGreaterEqual(frames, dur * 25)


class TestTemplates(unittest.TestCase):
    def _filled(self, name, values):
        wf = fill_workflow(load_template(CFG, name), values)
        self.assertNotIn("{{", json.dumps(wf), name)
        return wf

    def test_flux(self):
        self._filled("flux_klein_lockface.json",
                     {"PROMPT": "x", "REF_IMAGE": "r.png", "SEED": 1})

    def test_h3_first_last_and_reference_variant(self):
        wf = self._filled("h3_triprism_i2v.json",
                          {"PROMPT": "x", "FIRST_FRAME": "a.png",
                           "LAST_FRAME": "b.png", "SEED": 1,
                           "WIDTH": 832, "HEIGHT": 480, "FRAMES": 144})
        self.assertEqual(wf["11"]["class_type"], "MiniMaxH3ImageToVideo")
        rv = h3_reference_variant(wf)
        self.assertEqual(rv["11"]["class_type"], "MiniMaxH3ReferenceToVideo")
        self.assertNotIn("21", rv)
        self.assertEqual(rv["11"]["inputs"]["ref_images.ref_image_0"], ["10", 0])

    def test_infinitetalk_expand(self):
        wf = self._filled("infinitetalk.json",
                          {"PROMPT": "x", "FIRST_FRAME": "a.png",
                           "AUDIO": "a.wav", "SEED": 7,
                           "WIDTH": 832, "HEIGHT": 480, "FRAMES": 153})
        ex = expand_infinitetalk(wf, 153, 7)
        classes = [n["class_type"] for n in ex.values()]
        self.assertEqual(classes.count("WanInfiniteTalkToVideo"), 2)
        self.assertEqual(classes.count("ImageFromBatch"), 1)
        self.assertEqual(classes.count("BatchImagesNode"), 1)
        # 第二段必须带 previous_frames 续接
        second = [n for n in ex.values()
                  if n["class_type"] == "WanInfiniteTalkToVideo"
                  and "previous_frames" in n["inputs"]]
        self.assertEqual(len(second), 1)
        self.assertNotIn("{{", json.dumps(ex))

    def test_seedvr2(self):
        self._filled("seedvr2.json",
                     {"FIRST_FRAME": "c.mp4", "WIDTH": 1248,
                      "HEIGHT": 720, "FPS": 24})

    def test_template_model_files_in_manifest(self):
        """模板引用的模型文件名必须都在 models.json 清单里（防装完缺模型）。"""
        root = Path(__file__).resolve().parent.parent
        manifest = json.loads((root / "models.json").read_text(encoding="utf-8"))
        manifest_files = {Path(m["file"]).name for m in manifest["models"]}
        model_keys = {"unet_name", "clip_name", "vae_name", "lora_name",
                      "name", "audio_encoder_name", "upscaler_model"}
        for name in ("flux_klein_lockface.json", "h3_triprism_i2v.json",
                     "infinitetalk.json", "seedvr2.json"):
            wf = load_template(CFG, name)
            for node in wf.values():
                for key, val in node.get("inputs", {}).items():
                    if key in model_keys and isinstance(val, str) \
                            and val.endswith((".safetensors", ".gguf")):
                        self.assertIn(Path(val.replace("\\", "/")).name,
                                      manifest_files, f"{name}: {val}")


if __name__ == "__main__":
    unittest.main()
