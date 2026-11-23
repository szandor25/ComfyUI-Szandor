"""Plain STRING prompt with a browser-side MiniMax H3 syntax editor."""

import math


def time_seconds(value):
    """Hidden time widget value (seconds written by the editor) as a float; empty or invalid gives 0."""
    try:
        seconds = float(str(value).strip().replace(",", "."))
    except (TypeError, ValueError):
        return 0.0
    return seconds if math.isfinite(seconds) and seconds >= 0 else 0.0


class SzandorMiniMaxH3Prompt:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {"prompt": ("STRING", {
                "default": "",
                "multiline": True,
                "dynamicPrompts": False,
                "widgetType": "SZANDOR_H3_PROMPT",
            })},
            # Set by the editor from the "time" field of a dropped .json file; shown as a badge, not as a widget.
            "optional": {"time": ("STRING", {
                "default": "",
                "widgetType": "SZANDOR_H3_TIME",
                "socketless": True,
            })},
        }

    RETURN_TYPES = ("STRING", "FLOAT")
    RETURN_NAMES = ("prompt", "time")
    OUTPUT_TOOLTIPS = ("The prompt exactly as typed.", "Seconds from the dropped .json file (time / duration / end_time − start_time); 0 when not set.")
    FUNCTION = "encode"
    CATEGORY = "Szandor/Prompt"
    DESCRIPTION = "MiniMax H3 prompt editor with syntax highlighting, tag insertion and suggestions. Outputs the text exactly as typed and the time from a dropped .json file."

    def encode(self, prompt, time=""):
        return (prompt, time_seconds(time))


NODE_CLASS_MAPPINGS = {"SzandorMiniMaxH3Prompt": SzandorMiniMaxH3Prompt}
NODE_DISPLAY_NAME_MAPPINGS = {
    "SzandorMiniMaxH3Prompt": "MiniMax H3 Prompt Editor (Szandor)",
}
