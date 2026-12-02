"""Random LoRA Stack: keep a pool of LoRAs and apply a random subset on every run."""
import json
import math
import random

import comfy.sd
import comfy.utils
import folder_paths

# Read-only reuse of the LoRA Stack helpers (list of LoRAs, trigger lookup).
from .lora_stack_loader import _available_loras, _trigger_text, _triggers_for_lora


STRENGTH_LIMIT = 2.0
FINEST_STEP = 0.01


def _clamp_strength(value):
    return max(0.0, min(STRENGTH_LIMIT, float(value)))


def _row_range(row):
    """Return the row's own (low, high) strength range, or None to use the node's range."""
    values = (row.get("strength_min"), row.get("strength_max"))
    if not all(isinstance(value, (int, float)) and not isinstance(value, bool)
               and math.isfinite(value) for value in values):
        return None
    return tuple(sorted(_clamp_strength(value) for value in values))


def _draw_strength(rng, low, high, step):
    """Draw a strength from low, low + step, low + 2*step, ... up to high."""
    if step <= FINEST_STEP + 1e-9:
        # The finest step keeps the original continuous draw, so saved seeds give the same result.
        return round(rng.uniform(low, high), 2)
    steps = math.floor((high - low) / step + 1e-9)
    return round(min(high, low + rng.randint(0, steps) * step), 2)


def pick_loras(rows, count, strength_min, strength_max, seed, strength_step=FINEST_STEP):
    """Return (row, strength) pairs in pool order; the same seed gives the same draw.

    Each row may carry its own strength_min / strength_max; otherwise the node's range applies.
    Strengths are drawn from the range minimum in increments of strength_step.
    """
    step = max(FINEST_STEP, min(STRENGTH_LIMIT, float(strength_step)))
    node_range = tuple(sorted((_clamp_strength(strength_min), _clamp_strength(strength_max))))
    rng = random.Random(seed)
    count = max(0, min(int(count), len(rows)))
    indexes = sorted(rng.sample(range(len(rows)), count))
    picks = []
    for index in indexes:
        low, high = _row_range(rows[index]) or node_range
        picks.append((rows[index], _draw_strength(rng, low, high, step)))
    return picks


class SzandorRandomLoraStack:
    """Pick a number of LoRAs from a pool with random strengths in a chosen range."""

    def __init__(self):
        # Only the LoRAs of the last run stay cached, so memory use is bounded by lora_count.
        self._cache = {}

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "model": ("MODEL",),
                "clip": ("CLIP",),
                "lora_count": ("INT", {
                    "default": 3, "min": 1, "max": 100,
                    "tooltip": "How many LoRAs to draw from the pool. "
                               "If the pool is smaller, every LoRA in it is used.",
                }),
                "strength_min": ("FLOAT", {
                    "default": 0.5, "min": 0.0, "max": STRENGTH_LIMIT, "step": 0.05,
                    "tooltip": "Lowest strength a drawn LoRA can get, unless the LoRA has its own range in the pool.",
                }),
                "strength_max": ("FLOAT", {
                    "default": 1.0, "min": 0.0, "max": STRENGTH_LIMIT, "step": 0.05,
                    "tooltip": "Highest strength a drawn LoRA can get, unless the LoRA has its own range in the pool.",
                }),
                "seed": ("INT", {
                    "default": 0, "min": 0, "max": 0xFFFFFFFFFFFFFFFF,
                    "control_after_generate": True,
                    "tooltip": "Drives the draw. With 'randomize' every run picks new LoRAs; "
                               "the same seed always gives the same LoRAs and strengths.",
                }),
                "lora_pool": ("STRING", {"default": "[]"}),
            },
            "optional": {
                "prompt": ("STRING", {"forceInput": True}),
                # Optional so older workflows and API prompts without it keep working.
                "strength_step": ("FLOAT", {
                    "default": FINEST_STEP, "min": FINEST_STEP, "max": STRENGTH_LIMIT, "step": 0.01,
                    "tooltip": "Strength increment. Strengths are drawn from the range minimum in "
                               "steps of this size, e.g. 0.5 with a 0.5–1.5 range gives only "
                               "0.5, 1.0 or 1.5. Also applies to each LoRA's own range.",
                }),
            },
        }

    RETURN_TYPES = ("MODEL", "CLIP", "STRING", "STRING", "STRING")
    RETURN_NAMES = ("model", "clip", "trigger_words", "prompt_with_triggers", "selected_loras")
    FUNCTION = "apply"
    CATEGORY = "Szandor/LoRA"
    DESCRIPTION = ("Keeps a pool of LoRAs and on every run applies a random selection of them "
                   "with random strengths from the node's range or each LoRA's own range.")

    @staticmethod
    def _pool(lora_pool):
        """Return the rows that are in the pool, after checking every one is installed."""
        try:
            rows = json.loads(lora_pool or "[]")
        except (TypeError, json.JSONDecodeError) as error:
            raise ValueError("Invalid LoRA pool data in the workflow.") from error
        if not isinstance(rows, list):
            raise ValueError("The LoRA pool must be a JSON array.")

        available = set(_available_loras())
        pool, seen = [], set()
        for row in rows:
            if not isinstance(row, dict) or not row.get("enabled", True):
                continue
            name = row.get("name", "")
            if name in seen:
                continue
            if name not in available:
                raise FileNotFoundError(f"LoRA not found: {name}")
            seen.add(name)
            pool.append(row)
        return pool

    def _load(self, paths):
        cache = {path: self._cache.get(path) for path in paths}
        for path, weights in cache.items():
            if weights is None:
                cache[path] = comfy.utils.load_torch_file(path, safe_load=True)
        self._cache = cache
        return cache

    def apply(self, model, clip, lora_count, strength_min, strength_max, seed, lora_pool, prompt="",
              strength_step=FINEST_STEP):
        picks = pick_loras(self._pool(lora_pool), lora_count, strength_min, strength_max, seed,
                           strength_step)

        paths = {}
        for row, _strength in picks:
            path = folder_paths.get_full_path("loras", row["name"])
            if not path:
                raise FileNotFoundError(f"LoRA not found: {row['name']}")
            paths[row["name"]] = path
        weights = self._load(paths.values())

        triggers = []
        for row, strength in picks:
            if strength > 0:
                model, clip = comfy.sd.load_lora_for_models(
                    model, clip, weights[paths[row["name"]]], strength, strength,
                )
            if row.get("use_trigger", False):
                trigger = row.get("trigger")
                if trigger is None:
                    trigger = _triggers_for_lora(row["name"])["trigger"]
                trigger = _trigger_text(trigger)
                if trigger and trigger not in triggers:
                    triggers.append(trigger)

        trigger_words = ", ".join(triggers)
        combined_prompt = ", ".join(part for part in (trigger_words, prompt) if part)
        selected = [{"name": row["name"], "strength": strength} for row, strength in picks]
        summary = "\n".join(f"{item['name']}: {item['strength']:.2f}" for item in selected)
        if selected:
            print("[Szandor Random LoRA] " + ", ".join(
                f"{item['name']} ({item['strength']:.2f})" for item in selected))
        else:
            print("[Szandor Random LoRA] The pool is empty; the model is unchanged.")
        return {
            "ui": {"szandor_random_loras": selected},
            "result": (model, clip, trigger_words, combined_prompt, summary),
        }


NODE_CLASS_MAPPINGS = {"SzandorRandomLoraStack": SzandorRandomLoraStack}
NODE_DISPLAY_NAME_MAPPINGS = {"SzandorRandomLoraStack": "Random LoRA Stack (Szandor)"}
