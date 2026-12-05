"""Long Shot Planner / Collector tests: the sampling part of the workflow is replaced by a fake
that returns flat-colour clips, so the whole segment loop runs in seconds.

Needs ComfyUI itself (comfy, comfy_api) and its venv. Run from the repo with:
    COMFYUI_DIR=/path/to/ComfyUI /path/to/ComfyUI/.venv/Scripts/python tests/test_long_shot.py
COMFYUI_DIR can be left out when this repo sits in ComfyUI/custom_nodes.
"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import torch

REPO = Path(__file__).parents[1]
COMFYUI = Path(os.environ.get("COMFYUI_DIR") or REPO.parents[1])
HAVE_COMFY = (COMFYUI / "comfy_api").is_dir()
if HAVE_COMFY and str(COMFYUI) not in sys.path:
    sys.path.insert(0, str(COMFYUI))

W, H = 96, 64
SR = 16000
OVERLAP_VALUE = 250 / 255  # colour of the anchored frames in fake clips


def load_module():
    spec = importlib.util.spec_from_file_location("long_shot_under_test", REPO / "nodes/long_shot.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def colour(frames):
    """Mean value (0-255) of each frame."""
    return frames.mean(dim=(1, 2, 3)).mul(255)


def fake_generate(length, guide_frames, segment_index, size=(H, W)):
    """A clip of `length` frames whose anchored part has a marker colour and whose new part has
    the colour 20 * segment_index, with a matching mono audio track."""
    overlap = guide_frames.shape[0] if segment_index > 1 else 0
    images = torch.full((length, size[0], size[1], 3), 20 * segment_index / 255)
    images[:overlap] = OVERLAP_VALUE
    audio = {"waveform": torch.full((1, 1, round(length / 24 * SR)), 0.1 * segment_index), "sample_rate": SR}
    return images, audio


@unittest.skipUnless(HAVE_COMFY, "set COMFYUI_DIR to a ComfyUI checkout")
class LongShotTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load_module()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = patch.object(self.m.folder_paths, "get_output_directory", lambda: self.tmp.name)
        p.start()
        self.addCleanup(p.stop)
        self.image = torch.rand(1, H, W, 3)
        self.track = {"waveform": torch.linspace(-1, 1, SR * 40).reshape(1, 1, -1), "sample_rate": SR}

    def planner(self, **overrides):
        args = dict(project="test shot", image=self.image, prompt="walks\n---\nturns\n---\nwaves",
                    total_duration=23.0, segment_seconds=10.0, overlap_frames="39", audio_guide=True)
        args.update(overrides)
        return self.m.LongShotPlanner.execute(**args)

    def collector(self, plan, images, audio, **overrides):
        args = dict(plan=plan, images=images, audio=audio, soundtrack=self.m.SOUNDTRACK_ORIGINAL,
                    auto_continue=True, fps=24.0)
        args.update(overrides)
        return self.m.LongShotCollector.execute(**args)

    def run_shot(self, size=(H, W), **planner_args):
        """Plan, fake-generate and collect until the Planner reports the shot complete."""
        steps = []
        for _ in range(20):
            out = self.planner(**planner_args)
            if type(out.result[0]).__name__ == "ExecutionBlocker":
                self.assertEqual(len(out.result), 8)
                return steps, out
            prompt, length, guide_frames, guide_audio, plan, index, count, info = out.result
            images, audio = fake_generate(length, guide_frames, index, size)
            collected = self.collector(plan, images, audio)
            steps.append({"prompt": prompt, "length": length, "guide_frames": guide_frames,
                          "guide_audio": guide_audio, "plan": plan, "collected": collected})
        self.fail("the shot never finished")

    # ── planning ──

    def test_align_frames(self):
        self.assertEqual([self.m.align_frames(n) for n in (1, 5, 6, 124, 240, 362)], [5, 5, 22, 124, 243, 362])

    def test_plan_segments(self):
        segs = self.m.plan_segments(552, 240, 39)
        self.assertEqual([(s["length"], s["overlap"], s["keep"]) for s in segs],
                         [(243, 0, 243), (243, 39, 204), (158, 39, 105)])
        self.assertEqual(sum(s["keep"] for s in segs), 552)
        self.assertEqual(len(self.m.plan_segments(100, 240, 39)), 1)
        with self.assertRaisesRegex(ValueError, "less than 1 s"):
            self.m.plan_segments(1000, 60, 56)

    def test_split_prompts(self):
        self.assertEqual(self.m.split_prompts("a\n---\n\nb\n -----  \nc"), ["a", "b", "c"])
        self.assertEqual(self.m.split_prompts("one -- two\n---\n"), ["one -- two"])

    # ── the loop ──

    def test_full_shot_with_audio_guide(self):
        steps, done = self.run_shot(audio=self.track, audio_start=2.0)
        self.assertEqual(len(steps), 3)
        self.assertEqual([s["prompt"] for s in steps], ["walks", "turns", "waves"])
        self.assertEqual([s["length"] for s in steps], [243, 243, 158])
        self.assertTrue(done.result[4]["complete"])
        self.assertIn("already complete", done.result[7])

        # First segment anchors the start image; later ones the end of the shot so far.
        self.assertTrue(torch.equal(steps[0]["guide_frames"], self.image))
        for k, expected in ((1, 20), (2, 40)):
            frames = steps[k]["guide_frames"]
            self.assertEqual(frames.shape[0], 39)
            self.assertTrue(bool((colour(frames) - expected).abs().max() < 3), colour(frames)[:5])

        # Audio guide: the track from where each clip starts, overlap included.
        second = steps[1]["guide_audio"]["waveform"]
        start = round((2.0 + (243 - 39) / 24) * SR)
        self.assertTrue(torch.equal(second, self.track["waveform"][..., start:start + round(243 / 24 * SR)]))

        # The finished shot: every new frame once, no anchored frames, the original audio.
        video, finished, info, final = steps[-1]["collected"].result
        self.assertIs(final, video)
        self.assertTrue(finished)
        components = video.get_components()
        values = colour(components.images)
        self.assertEqual(len(values), 552)
        self.assertFalse(bool((values > 200).any()), "anchored overlap frames reached the shot")
        self.assertAlmostEqual(float(values[0]), 20, delta=3)
        self.assertAlmostEqual(float(values[243]), 40, delta=3)
        self.assertAlmostEqual(float(values[-1]), 60, delta=3)
        # AAC pads the last frame: up to 1024 extra samples.
        self.assertAlmostEqual(components.audio["waveform"].shape[-1], 23 * SR, delta=1024)
        self.assertTrue(os.path.isfile(self.m.final_path(steps[0]["plan"]["directory"])))
        ui = steps[-1]["collected"].ui["szandor_long_shot"][0]
        self.assertEqual((ui["finished"], ui["continue"]), (True, False))
        self.assertTrue(steps[0]["collected"].ui["szandor_long_shot"][0]["continue"])

    def test_without_audio_anchors_generated_tail_audio(self):
        steps, _ = self.run_shot(total_duration=15.0)
        self.assertIsNone(steps[0]["guide_audio"])
        tail = steps[1]["guide_audio"]
        self.assertAlmostEqual(tail["waveform"].shape[-1] / tail["sample_rate"], 39 / 24, delta=0.05)
        self.assertAlmostEqual(float(tail["waveform"].mean()), 0.1, delta=0.02)
        video, finished, _ = steps[-1]["collected"].result[:3]
        self.assertTrue(finished)
        self.assertAlmostEqual(video.get_duration(), 15.0, delta=0.1)

    def test_soundtrack_only_does_not_anchor_the_track(self):
        steps, _ = self.run_shot(total_duration=15.0, audio=self.track, audio_guide=False)
        self.assertIsNone(steps[0]["guide_audio"])
        self.assertAlmostEqual(float(steps[1]["guide_audio"]["waveform"].mean()), 0.1, delta=0.02)
        # The track stays in sync (checked away from AAC's start-up transient).
        components = steps[-1]["collected"].result[0].get_components()
        for second in (5, 10, 14):
            at = second * SR
            self.assertTrue(torch.allclose(components.audio["waveform"][0, 0, at:at + 100],
                                           self.track["waveform"][0, 0, at:at + 100], atol=0.01), second)

    def test_short_audio_is_continued_with_generated_sound(self):
        short = {"waveform": torch.full((1, 1, SR * 5), -0.5), "sample_rate": SR}
        steps, _ = self.run_shot(total_duration=15.0, audio=short)
        # The track ends inside segment 1, so segment 2 anchors the generated tail instead.
        self.assertAlmostEqual(float(steps[1]["guide_audio"]["waveform"].mean()), 0.1, delta=0.02)
        audio = steps[-1]["collected"].result[0].get_components().audio
        wave, sr = audio["waveform"][0, 0], audio["sample_rate"]
        self.assertAlmostEqual(wave.shape[-1] / sr, 15.0, delta=0.1)
        self.assertAlmostEqual(float(wave[int(2 * sr):int(4.5 * sr)].mean()), -0.5, delta=0.03)  # original
        self.assertAlmostEqual(float(wave[int(6 * sr):int(9 * sr)].mean()), 0.1, delta=0.03)  # segment 1 sound
        self.assertAlmostEqual(float(wave[int(12 * sr):int(14.5 * sr)].mean()), 0.2, delta=0.03)  # segment 2

    def test_changed_prompt_regenerates_from_that_segment(self):
        steps, _ = self.run_shot()
        files = steps[-1]["plan"]["files"]
        steps2, _ = self.run_shot(prompt="walks\n---\nsits down\n---\nwaves")
        self.assertEqual([s["plan"]["index"] for s in steps2], [2, 3])
        self.assertEqual(steps2[0]["prompt"], "sits down")
        new_files = steps2[-1]["plan"]["files"]
        self.assertEqual(new_files[0], files[0])
        self.assertFalse(os.path.exists(files[1]), "the replaced segment file was left behind")
        self.assertEqual(sorted(os.listdir(os.path.dirname(files[0]))),
                         sorted([os.path.basename(f) for f in new_files] + ["test shot_final.mp4"]))

    def test_deleted_segment_is_made_again(self):
        steps, _ = self.run_shot()
        os.remove(steps[1]["plan"]["files"][1])
        out = self.planner()
        self.assertEqual(out.result[5], 2)

    def test_fingerprint_changes_when_a_segment_is_saved(self):
        before = self.m.LongShotPlanner.fingerprint_inputs(project="test shot")
        out = self.planner()
        images, audio = fake_generate(out.result[1], out.result[2], 1)
        self.collector(out.result[4], images, audio)
        self.assertNotEqual(self.m.LongShotPlanner.fingerprint_inputs(project="test shot"), before)

    def test_collector_resizes_to_the_first_segment(self):
        out = self.planner(total_duration=15.0)
        images, audio = fake_generate(out.result[1], out.result[2], 1)
        self.collector(out.result[4], images, audio)
        out = self.planner(total_duration=15.0)
        images, audio = fake_generate(out.result[1], out.result[2], 2, size=(H * 2, W * 2))
        video, finished, _ = self.collector(out.result[4], images, audio).result[:3]
        self.assertTrue(finished)
        self.assertEqual(video.get_dimensions(), (W, H))

    def test_without_start_image_first_segment_anchors_nothing(self):
        out = self.planner(image=None, total_duration=15.0)
        self.assertIsNone(out.result[2])
        self.assertIsNone(out.result[3])
        positive, latent = [[torch.zeros(1, 4, 8), {}]], {"samples": torch.zeros(1)}
        guided, kept = self.m.LongShotGuide.execute(positive=positive, latent=latent, plan=out.result[4]).result
        self.assertIs(guided, positive)
        self.assertIs(kept, latent)

    def test_guide_anchors_frames_and_keeps_audio_in_the_latent(self):
        from comfy_extras.nodes_minimax_h3 import _av_latent

        class FakeVae:
            audio_sample_rate = SR

            def encode(self, x):
                self.shape = tuple(x.shape)
                return torch.zeros(1, 24, 1, 4, 6) if x.ndim == 4 else torch.full((1, 32, 2, 10), 0.5)

        # Segment 2 of a shot with audio: guide frames from segment 1 and the track.
        out = self.planner(audio=self.track, total_duration=15.0)
        images, audio = fake_generate(out.result[1], out.result[2], 1)
        self.collector(out.result[4], images, audio)
        plan = self.planner(audio=self.track, total_duration=15.0).result[4]

        vae, audio_vae = FakeVae(), FakeVae()
        latent = _av_latent(96, 64, 31, 300)
        positive = [[torch.zeros(1, 4, 8), {}]]
        guided, guided_latent = self.m.LongShotGuide.execute(positive=positive, latent=latent, plan=plan, vae=vae,
                                                             audio_vae=audio_vae).result
        keyframes = guided[0][1]["minimax_keyframes"]
        self.assertEqual(len(keyframes), 1)
        self.assertEqual(keyframes[0]["resolved_frame_index"], 0)
        self.assertIn("latent", keyframes[0])
        self.assertNotIn("audio_latent", keyframes[0])  # audio goes into the latent instead
        self.assertEqual(vae.shape, (39, 64, 96, 3))

        video, audio_part = guided_latent["samples"].unbind()
        video_mask, audio_mask = guided_latent["noise_mask"].unbind()
        self.assertEqual(tuple(video.shape), tuple(latent["samples"].unbind()[0].shape))
        self.assertEqual(audio_part.shape[-1], 300)
        self.assertTrue(bool((audio_part[..., :10] == 0.5).all()))
        self.assertTrue(bool((audio_mask[..., :10] == 0).all()) and bool((audio_mask[..., 10:] == 1).all()))
        self.assertTrue(bool((video_mask == 1).all()))
        with self.assertRaisesRegex(ValueError, "video VAE"):
            self.m.LongShotGuide.execute(positive=positive, latent=latent, plan=plan, audio_vae=audio_vae)

    # ── a complete shot ──

    def test_final_video_only_once_the_shot_is_finished(self):
        steps, _ = self.run_shot(total_duration=15.0)
        first, last = steps[0]["collected"].result, steps[-1]["collected"].result
        self.assertEqual(type(first[3]).__name__, "ExecutionBlocker")
        self.assertIsNone(first[3].message)  # silent: post-processing just waits
        self.assertIs(last[3], last[0])
        self.assertAlmostEqual(last[3].get_duration(), 15.0, delta=0.1)

    def test_lazy_inputs_are_skipped_for_a_complete_shot(self):
        status = self.m.LongShotCollector.check_lazy_status
        self.assertEqual(status(plan={"complete": True}, images=None, audio=None), [])
        self.assertEqual(sorted(status(plan={}, images=None, audio=None)), ["audio", "images"])
        self.assertEqual(status(plan={}, images=None), ["images"])  # audio not connected
        self.assertEqual(status(plan={}, images=torch.zeros(1), audio={}), [])

    def test_run_again_on_a_complete_shot_hands_the_shot_on(self):
        self.run_shot(total_duration=15.0, audio=self.track)
        out = self.planner(total_duration=15.0, audio=self.track)
        self.assertEqual([type(v).__name__ for v in out.result[:4]], ["ExecutionBlocker"] * 4)
        self.assertTrue(all(v.message is None for v in out.result[:4]))
        plan = out.result[4]
        target = self.m.final_path(plan["directory"])
        made = os.path.getmtime(target)

        result = self.collector(plan, None, None)
        video, finished, info, final = result.result
        self.assertTrue(finished)
        self.assertIs(final, video)
        self.assertAlmostEqual(video.get_duration(), 15.0, delta=0.1)
        self.assertEqual(os.path.getmtime(target), made, "the finished shot was written again")
        ui = result.ui["szandor_long_shot"][0]
        self.assertEqual((ui["already"], ui["finished"], ui["continue"]), (True, True, False))

        # The joined file was deleted: it is joined again from the segments.
        os.remove(target)
        video = self.collector(plan, None, None).result[3]
        self.assertTrue(os.path.isfile(target))
        self.assertAlmostEqual(video.get_duration(), 15.0, delta=0.1)
        components = video.get_components()
        at = 10 * SR
        self.assertTrue(torch.allclose(components.audio["waveform"][0, 0, at:at + 100],
                                       self.track["waveform"][0, 0, at:at + 100], atol=0.01))

    # ── per-segment times ──

    def test_split_timed_prompts(self):
        self.assertEqual(self.m.split_timed_prompts("time: 8.5\nwalks\n---\nturns\n---\nCzas = 00:06\nwaves"),
                         [("walks", 8.5), ("turns", None), ("waves", 6.0)])
        with self.assertRaisesRegex(ValueError, "Unrecognized segment time"):
            self.m.split_timed_prompts("time: soon\nwalks")
        with self.assertRaisesRegex(ValueError, "no prompt"):
            self.m.split_timed_prompts("time: 5")

    def test_plan_segments_with_own_times(self):
        segs = self.m.plan_segments(360, 240, 22, [120, 144, 96])
        self.assertEqual([s["keep"] for s in segs], [120, 144, 96])
        self.assertEqual([s["overlap"] for s in segs], [0, 22, 22])
        for s in segs:
            self.assertGreaterEqual(s["length"], s["overlap"] + s["keep"])
            self.assertEqual(s["length"], self.m.align_frames(s["overlap"] + s["keep"]))
        # Past the timed segments the default clip length takes over.
        segs = self.m.plan_segments(600, 240, 22, [120])
        self.assertEqual(segs[0]["keep"], 120)
        self.assertEqual(sum(s["keep"] for s in segs), 600)
        with self.assertRaisesRegex(ValueError, "at least 1 s"):
            self.m.plan_segments(200, 240, 22, [120, 12])

    def test_time_lines_set_segment_lengths_and_the_shot_length(self):
        steps, _ = self.run_shot(total_duration=0.0,
                                 prompt="time: 5\nwalks\n---\ntime: 6.5\nturns\n---\ntime: 4\nwaves")
        self.assertEqual([s["prompt"] for s in steps], ["walks", "turns", "waves"])
        self.assertEqual([s["plan"]["keep"] for s in steps], [120, 156, 96])
        video = steps[-1]["collected"].result[0]
        self.assertAlmostEqual(video.get_duration(), 15.5, delta=0.1)

    def test_json_folder_segments(self):
        folder = os.path.join(self.tmp.name, "prompts")
        os.makedirs(folder)
        files = {"2.json": {"time": "6.5s", "prompt": "turns"},
                 "10.json": {"start_time": 1, "end_time": "00:05", "text": "waves"},
                 "1.json": {"time": 5, "prompt": "walks"},
                 "notes.txt": "ignored"}
        for name, data in files.items():
            with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                f.write(json.dumps(data) if isinstance(data, dict) else data)
        self.assertEqual(self.m.read_json_segments(folder), [("walks", 5.0), ("turns", 6.5), ("waves", 4.0)])

        # The prompt widget is ignored; the audio is longer than the shot and does not set its length.
        before = self.m.LongShotPlanner.fingerprint_inputs(project="test shot", json_folder=folder)
        steps, _ = self.run_shot(total_duration=0.0, prompt="ignored", json_folder=folder, audio=self.track)
        self.assertEqual([s["prompt"] for s in steps], ["walks", "turns", "waves"])
        self.assertAlmostEqual(steps[-1]["collected"].result[0].get_duration(), 15.5, delta=0.1)

        # Editing a json file makes the Planner run again and regenerate from that segment.
        with open(os.path.join(folder, "2.json"), "w", encoding="utf-8") as f:
            json.dump({"time": 6.5, "prompt": "sits down"}, f)
        os.utime(os.path.join(folder, "2.json"), ns=(1, 1))
        self.assertNotEqual(self.m.LongShotPlanner.fingerprint_inputs(project="test shot", json_folder=folder), before)
        out = self.planner(total_duration=0.0, json_folder=folder, audio=self.track)
        self.assertEqual((out.result[0], out.result[5]), ("sits down", 2))

    def test_json_folder_errors(self):
        with self.assertRaisesRegex(ValueError, "is not a folder"):
            self.planner(json_folder=os.path.join(self.tmp.name, "missing"))
        folder = os.path.join(self.tmp.name, "bad")
        os.makedirs(folder)
        with self.assertRaisesRegex(ValueError, "no .json files"):
            self.planner(json_folder=folder)
        with open(os.path.join(folder, "1.json"), "w", encoding="utf-8") as f:
            f.write('{"time": 5}')
        with self.assertRaisesRegex(ValueError, "no prompt"):
            self.planner(json_folder=folder)

    def test_needs_a_length(self):
        with self.assertRaisesRegex(ValueError, "total_duration"):
            self.planner(total_duration=0.0)
        out = self.planner(total_duration=0.0, audio=self.track, audio_start=30.0)
        self.assertEqual(out.result[6], 1)  # 10 s of audio left: one clip


if __name__ == "__main__":
    unittest.main()
