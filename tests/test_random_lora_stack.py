"""Random LoRA Stack tests with ComfyUI model loading stubbed out."""
import importlib
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch


NODES_DIR = Path(__file__).parents[1] / "nodes"


def load_node():
    comfy = ModuleType("comfy")
    comfy.sd = SimpleNamespace(load_lora_for_models=Mock(
        side_effect=lambda model, clip, _weights, strength, _clip_strength:
            (model + [strength], clip)))
    comfy.utils = SimpleNamespace(load_torch_file=Mock(side_effect=lambda path, **_: {"path": path}))
    paths = SimpleNamespace(
        get_filename_list=Mock(return_value=[f"lora{i}.safetensors" for i in range(10)]),
        get_full_path=Mock(side_effect=lambda _folder, name: f"/loras/{name}"),
    )
    routes = SimpleNamespace(get=lambda _: lambda handler: handler)
    package = ModuleType("szandor_test_nodes")
    package.__path__ = [str(NODES_DIR)]
    modules = {
        "comfy": comfy, "comfy.sd": comfy.sd, "comfy.utils": comfy.utils,
        "folder_paths": paths, "aiohttp": SimpleNamespace(web=SimpleNamespace()),
        "server": SimpleNamespace(PromptServer=SimpleNamespace(instance=SimpleNamespace(routes=routes))),
        "szandor_test_nodes": package,
    }
    with patch.dict(sys.modules, modules):
        return importlib.import_module("szandor_test_nodes.random_lora_stack")


def pool(count=10, **changes):
    return [{"name": f"lora{i}.safetensors", "enabled": True, "trigger": f"t{i}",
             "use_trigger": True, **changes} for i in range(count)]


class RandomLoraStackTests(unittest.TestCase):
    def setUp(self):
        self.module = load_node()
        self.node = self.module.SzandorRandomLoraStack()

    def run_node(self, rows, count=3, low=0.5, high=1.0, seed=1, prompt="portrait"):
        return self.node.apply([], "clip", count, low, high, seed, json.dumps(rows), prompt)

    def test_draws_requested_count_in_range_and_reports_them(self):
        output = self.run_node(pool())
        model, clip, triggers, prompt, summary = output["result"]
        picked = output["ui"]["szandor_random_loras"]
        self.assertEqual(len(picked), 3)
        self.assertEqual(len({item["name"] for item in picked}), 3)
        self.assertTrue(all(0.5 <= item["strength"] <= 1.0 for item in picked))
        self.assertEqual(model, [item["strength"] for item in picked])
        self.assertEqual(clip, "clip")
        expected = [f"t{item['name'][4]}" for item in picked]
        self.assertEqual(triggers, ", ".join(expected))
        self.assertEqual(prompt, ", ".join(expected) + ", portrait")
        self.assertEqual(summary.splitlines(), [f"{item['name']}: {item['strength']:.2f}" for item in picked])

    def test_same_seed_repeats_and_different_seeds_vary(self):
        first = self.run_node(pool(), seed=42)["ui"]["szandor_random_loras"]
        self.assertEqual(self.run_node(pool(), seed=42)["ui"]["szandor_random_loras"], first)
        draws = {json.dumps(self.run_node(pool(), seed=seed)["ui"]["szandor_random_loras"])
                 for seed in range(20)}
        self.assertGreater(len(draws), 10)

    def test_every_pool_member_can_be_drawn(self):
        names = set()
        for seed in range(200):
            names.update(item["name"] for item in self.run_node(pool(), seed=seed)["ui"]["szandor_random_loras"])
        self.assertEqual(len(names), 10)

    def test_excluded_rows_never_drawn_and_small_pool_uses_all(self):
        rows = pool()
        for row in rows[2:]:
            row["enabled"] = False
        for seed in range(30):
            picked = self.run_node(rows, count=5, seed=seed)["ui"]["szandor_random_loras"]
            self.assertEqual([item["name"] for item in picked], ["lora0.safetensors", "lora1.safetensors"])

    def test_reversed_and_fixed_ranges(self):
        for seed in range(20):
            for item in self.run_node(pool(), low=1.4, high=0.6, seed=seed)["ui"]["szandor_random_loras"]:
                self.assertTrue(0.6 <= item["strength"] <= 1.4)
        fixed = self.run_node(pool(), low=0.8, high=0.8)["ui"]["szandor_random_loras"]
        self.assertEqual([item["strength"] for item in fixed], [0.8, 0.8, 0.8])

    def test_per_lora_range_overrides_node_range(self):
        rows = pool(2)
        rows[0].update(strength_min=1.6, strength_max=1.2)
        for seed in range(30):
            picked = {item["name"]: item["strength"]
                      for item in self.run_node(rows, count=2, seed=seed)["ui"]["szandor_random_loras"]}
            self.assertTrue(1.2 <= picked["lora0.safetensors"] <= 1.6)
            self.assertTrue(0.5 <= picked["lora1.safetensors"] <= 1.0)
        rows[0].update(strength_min=0.9, strength_max=0.9)
        self.assertEqual(self.run_node(rows, count=2)["ui"]["szandor_random_loras"][0]["strength"], 0.9)

    def test_incomplete_or_invalid_row_range_uses_node_range(self):
        for changes in ({"strength_min": 1.8}, {"strength_min": "1.8", "strength_max": 1.9},
                        {"strength_min": True, "strength_max": 1.9},
                        {"strength_min": float("nan"), "strength_max": 1.9},
                        {"strength_min": None, "strength_max": None}):
            rows = pool(1)
            rows[0].update(changes)
            for seed in range(10):
                strength = self.run_node(rows, seed=seed)["ui"]["szandor_random_loras"][0]["strength"]
                self.assertTrue(0.5 <= strength <= 1.0, changes)
        rows = pool(1)
        rows[0].update(strength_min=-3, strength_max=9)
        strength = self.run_node(rows)["ui"]["szandor_random_loras"][0]["strength"]
        self.assertTrue(0.0 <= strength <= 2.0)

    def test_rows_without_own_range_keep_the_same_draw_for_a_seed(self):
        before = self.module.pick_loras(pool(), 3, 0.5, 1.0, 7)
        rows = pool()
        rows[9].update(strength_min=0.1, strength_max=0.2)
        after = self.module.pick_loras(rows, 3, 0.5, 1.0, 7)
        self.assertEqual([(row["name"], s) for row, s in before if row["name"] != "lora9.safetensors"],
                         [(row["name"], s) for row, s in after if row["name"] != "lora9.safetensors"])

    def strengths(self, rows=None, seeds=range(200), **options):
        found = set()
        for seed in seeds:
            output = self.node.apply([], "clip", options.get("count", 3), options.get("low", 0.5),
                                     options.get("high", 1.5), seed, json.dumps(rows or pool()),
                                     "", options.get("step", 0.5))
            found.update(item["strength"] for item in output["ui"]["szandor_random_loras"])
        return found

    def test_step_limits_strengths_to_increments_from_the_range_minimum(self):
        self.assertEqual(self.strengths(), {0.5, 1.0, 1.5})
        self.assertEqual(self.strengths(low=0.3, high=1.3), {0.3, 0.8, 1.3})
        self.assertEqual(self.strengths(low=0.3, high=1.2), {0.3, 0.8})
        self.assertEqual(self.strengths(low=0.2, high=1.0, step=0.25), {0.2, 0.45, 0.7, 0.95})
        self.assertEqual(self.strengths(low=0.6, high=0.9), {0.6})
        self.assertEqual(self.strengths(low=1.5, high=0.5), {0.5, 1.0, 1.5})

    def test_step_applies_to_each_loras_own_range(self):
        rows = pool(1)
        rows[0].update(strength_min=0.2, strength_max=1.0)
        self.assertEqual(self.strengths(rows, step=0.4), {0.2, 0.6, 1.0})

    def test_out_of_range_steps_are_clamped(self):
        self.assertEqual(self.strengths(step=5), {0.5})
        values = self.strengths(step=0, seeds=range(30))
        self.assertTrue(all(0.5 <= value <= 1.5 for value in values))
        self.assertGreater(len(values), 20)

    def test_default_step_keeps_previous_draws_for_saved_seeds(self):
        import random
        for seed in range(20):
            rng = random.Random(seed)
            indexes = sorted(rng.sample(range(10), 3))
            expected = [(f"lora{i}.safetensors", round(rng.uniform(0.5, 1.0), 2)) for i in indexes]
            picked = self.run_node(pool(), seed=seed)["ui"]["szandor_random_loras"]
            self.assertEqual([(item["name"], item["strength"]) for item in picked], expected)

    def test_unchecked_trigger_not_added_and_empty_pool_passes_through(self):
        result = self.run_node(pool(use_trigger=False))["result"]
        self.assertEqual(result[2:4], ("", "portrait"))
        empty = self.run_node([])
        self.assertEqual(empty["result"], ([], "clip", "", "portrait", ""))
        self.assertEqual(empty["ui"]["szandor_random_loras"], [])

    def test_missing_pool_file_fails_before_drawing(self):
        rows = pool(3) + [{"name": "gone.safetensors", "enabled": True}]
        with self.assertRaisesRegex(FileNotFoundError, "gone.safetensors"):
            self.run_node(rows)
        rows[-1]["enabled"] = False
        self.assertEqual(len(self.run_node(rows)["ui"]["szandor_random_loras"]), 3)

    def test_invalid_pool_data(self):
        for value in ("broken", '{"name": "x"}'):
            with self.assertRaises(ValueError):
                self.node.apply([], "clip", 3, 0.5, 1.0, 1, value)

    def test_cache_keeps_only_the_last_draw(self):
        load = self.module.comfy.utils.load_torch_file
        self.run_node(pool(), seed=5)
        self.run_node(pool(), seed=5)
        self.assertEqual(load.call_count, 3)
        self.run_node(pool(), count=1, seed=6)
        self.assertEqual(len(self.node._cache), 1)


if __name__ == "__main__":
    unittest.main()
