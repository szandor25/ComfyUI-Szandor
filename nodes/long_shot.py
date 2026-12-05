"""Long Shot for local MiniMax H3: Planner and Collector nodes around your own H3 workflow.

The Planner sits before the sampling part of a workflow and hands it what the next segment
needs: its prompt, its length in frames, the frames to anchor at its start (the start image
for the first segment, the end of the shot so far for the others) and the audio to anchor.
The Collector sits after decoding: it cuts the anchored overlap, saves the segment, asks the
browser to queue the same prompt again for the next segment, and joins the finished shot.

Segments are saved as output/szandor_long_shot/<project>/seg_NNN_<key>.mp4. The key chains
the start image, prompts, lengths and anchored audio of every segment up to that one, so
changing the prompt of segment 4 regenerates segments 4 and later, and deleting a segment
file regenerates it and everything after it.
"""
import glob
import hashlib
import json
import logging
import math
import os
import re
from fractions import Fraction

import torch

import comfy.utils
import folder_paths
from comfy_api.latest import IO, InputImpl, Types, VideoComponents
from comfy_execution.graph_utils import ExecutionBlocker

LOG = "[Long Shot]"
FPS = 24  # MiniMax H3 generates 24 fps video
OVERLAP_CHOICES = ["22", "39", "56"]  # 17k + 5, the clip lengths Add Guide for MiniMax H3 keeps whole
SOUNDTRACK_ORIGINAL = "original audio"
SOUNDTRACK_GENERATED = "generated audio"
PLAN = IO.Custom("SZANDOR_LONG_SHOT_PLAN")

MISSING = object()  # an unconnected optional input in check_lazy_status
PROMPT_SEPARATOR = re.compile(r"^[ \t]*-{3,}[ \t]*$", re.MULTILINE)


# ─── planning ─────────────────────────────────────────────────────────────

def align_frames(count: int) -> int:
    """Snap up to MiniMax H3's 17k + 5 frame grid (5, 22, 39, ... 124 ... 362)."""
    count = max(5, int(count))
    return count + (5 - count % 17) % 17


def plan_segments(total_frames: int, clip_frames: int, overlap: int, keeps: list | None = None) -> list[dict]:
    """Segments covering `total_frames`. Each generated clip is about `clip_frames` long; every
    clip after the first starts with `overlap` frames anchored to the end of the previous one,
    so it adds `length - overlap` new frames. `keep` is how many new frames the shot uses.

    `keeps` optionally sets, per segment, how many frames it adds to the shot (its own length in
    the finished shot); a missing or None entry uses `clip_frames`."""
    if total_frames < 1:
        raise ValueError("The shot must be longer than 0 seconds.")
    keeps = keeps or []
    clip = align_frames(clip_frames)
    segments = []
    produced = 0
    while produced < total_frames:
        i = len(segments)
        ov = overlap if segments else 0
        needed = total_frames - produced
        want = keeps[i] if i < len(keeps) else None
        if want is not None:
            if want < FPS:
                raise ValueError(f"Segment {i + 1} is {want / FPS:.2f}s long; a segment needs at least 1 s.")
            keep = min(want, needed)
            length = align_frames(ov + keep)
        else:
            if needed > clip - ov and clip - overlap < FPS:
                raise ValueError(
                    f"segment_seconds ({clip / FPS:.1f}s) leaves less than 1 s of new footage after the "
                    f"{overlap}-frame overlap; make the segments longer or the overlap shorter."
                )
            length = align_frames(min(clip, ov + needed))
            keep = min(length - ov, needed)
        segments.append({"index": i + 1, "start": produced, "overlap": ov, "length": length, "keep": keep})
        produced += keep
    return segments


def split_prompts(text: str) -> list[str]:
    """Prompt blocks separated by a line of three or more dashes; empty blocks are dropped."""
    return [part.strip() for part in PROMPT_SEPARATOR.split(text or "") if part.strip()]


TIME_LINE = re.compile(r"^\s*(?:time|czas|duration)\s*[:=]\s*(.+?)\s*$", re.IGNORECASE)
JSON_TIME_KEYS = ("time", "duration", "seconds", "czas")  # as Folder Media + Prompt Loader reads them
JSON_PROMPT_KEYS = ("prompt", "text", "positive")


def parse_seconds(value) -> float | None:
    """5, 5.5, "5", "5,5", "5s", "5.5 sek", "00:05", "00:01:02.5" -> seconds; anything else -> None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) and value >= 0 else None
    if not isinstance(value, str):
        return None
    text = value.strip().lower().replace(",", ".")
    if ":" in text:
        try:
            seconds = 0.0
            for part in text.split(":"):
                seconds = seconds * 60 + float(part)
            return seconds if seconds >= 0 else None
        except ValueError:
            return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(s|sec|sek|seconds|sekund[y]?)?", text)
    return float(match.group(1)) if match else None


def split_timed_prompts(text: str) -> list[tuple[str, float | None]]:
    """Prompt blocks, each optionally starting with a line 'time: 8.5' (its length in the shot)."""
    blocks = []
    for block in split_prompts(text):
        lines = block.splitlines()
        match = TIME_LINE.match(lines[0])
        seconds = None
        if match:
            seconds = parse_seconds(match.group(1))
            if seconds is None:
                raise ValueError(f"Unrecognized segment time {lines[0].strip()!r}; write e.g. 'time: 8.5'.")
            block = "\n".join(lines[1:]).strip()
            if not block:
                raise ValueError(f"The block starting with {lines[0].strip()!r} has no prompt.")
        blocks.append((block, seconds))
    return blocks


def _natural_key(name: str):
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def json_files(folder: str) -> list[str]:
    folder = (folder or "").strip().strip('"')
    if not os.path.isdir(folder):
        raise ValueError(f"json_folder {folder!r} is not a folder.")
    names = sorted((n for n in os.listdir(folder) if n.lower().endswith(".json")), key=_natural_key)
    if not names:
        raise ValueError(f"json_folder {folder!r} has no .json files.")
    return [os.path.join(folder, n) for n in names]


def read_json_segments(folder: str) -> list[tuple[str, float | None]]:
    """One segment per .json file of the folder, in name order: {"time": seconds, "prompt": "..."}.
    The time can also be duration / seconds / czas, or end_time - start_time."""
    blocks = []
    for path in json_files(folder):
        name = os.path.basename(path)
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            raise ValueError(f"{name}: not valid JSON ({exc}).") from exc
        if not isinstance(data, dict):
            raise ValueError(f'{name}: expected an object {{"time": ..., "prompt": ...}}.')
        prompt = next((data[k] for k in JSON_PROMPT_KEYS if isinstance(data.get(k), str) and data[k].strip()), "")
        if not prompt:
            raise ValueError(f"{name}: no prompt.")
        key = next((k for k in JSON_TIME_KEYS if data.get(k) is not None), None)
        seconds = parse_seconds(data[key]) if key else None
        if key is None and data.get("end_time") is not None:
            start, end = parse_seconds(data.get("start_time", 0)), parse_seconds(data["end_time"])
            seconds = end - start if start is not None and end is not None and end > start else None
            key = "end_time"
        if key is not None and seconds is None:
            raise ValueError(f"{name}: unrecognized time {data.get(key)!r}.")
        blocks.append((prompt.strip(), seconds))
    return blocks


def prompt_for(prompts: list[str], index: int) -> str:
    """Prompt of segment `index` (0-based); segments past the last block reuse it."""
    return prompts[min(index, len(prompts) - 1)] if prompts else ""


def project_dir(project: str) -> str:
    name = re.sub(r"[^\w\- .]", "_", (project or "").strip()).strip(" .") or "long_shot"
    return os.path.join(folder_paths.get_output_directory(), "szandor_long_shot", name)


def segment_path(directory: str, index: int, key: str) -> str:
    return os.path.join(directory, f"seg_{index:03d}_{key[:16]}.mp4")


def final_path(directory: str) -> str:
    return os.path.join(directory, f"{os.path.basename(directory)}_final.mp4")


def _digest(*parts) -> str:
    h = hashlib.sha256()
    for part in parts:
        if isinstance(part, torch.Tensor):
            h.update(part.detach().cpu().contiguous().numpy().tobytes())
        else:
            h.update(str(part).encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()


def slice_audio(audio: dict, start_s: float, length_s: float) -> dict | None:
    sample_rate = int(audio["sample_rate"])
    waveform = audio["waveform"]
    start = max(0, int(round(start_s * sample_rate)))
    end = min(waveform.shape[-1], start + int(round(length_s * sample_rate)))
    if end <= start:
        return None
    return {"waveform": waveform[..., start:end].contiguous(), "sample_rate": sample_rate}


# ─── reading saved segments ───────────────────────────────────────────────

def read_tail(paths: list[str], frames: int) -> tuple[torch.Tensor, dict | None]:
    """The last `frames` frames of the shot so far (and their audio), across segment files."""
    images, audios = [], []
    needed = frames
    for path in reversed(paths):
        if needed <= 0:
            break
        clip = InputImpl.VideoFromFile(path, start_time=-(needed + 2) / FPS)
        components = clip.get_components()
        taken = components.images[-needed:]
        images.insert(0, taken)
        audio = components.audio
        if audio is not None:
            sample_rate = int(audio["sample_rate"])
            samples = int(round(taken.shape[0] / FPS * sample_rate))
            audios.insert(0, {"waveform": audio["waveform"][..., -samples:], "sample_rate": sample_rate})
        needed -= taken.shape[0]
    tail = torch.cat(images, dim=0)
    if len(audios) != len(images) or len({a["sample_rate"] for a in audios}) > 1:
        return tail, None
    waveform = torch.cat([a["waveform"] for a in audios], dim=-1)
    return tail, {"waveform": waveform, "sample_rate": audios[0]["sample_rate"]}


def read_audio(path: str, fps: float = FPS) -> dict | None:
    """The audio track of a segment file, cut to the length of its video (AAC pads the last frame)."""
    import av
    import numpy as np

    with av.open(path) as container:
        if not container.streams.audio:
            return None
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="fltp", layout=stream.layout.name, rate=stream.rate)
        chunks = [frame.to_ndarray() for decoded in container.decode(stream) for frame in resampler.resample(decoded)]
        chunks += [frame.to_ndarray() for frame in resampler.resample(None)]
        sample_rate = stream.rate
    if not chunks:
        return None
    waveform = torch.from_numpy(np.concatenate(chunks, axis=1)).unsqueeze(0)
    seconds = InputImpl.VideoFromFile(path).get_frame_count() / fps
    return {"waveform": waveform[..., :int(round(seconds * sample_rate))], "sample_rate": sample_rate}


def join_audio(parts: list[dict | None]) -> dict | None:
    if not parts or any(part is None for part in parts) or len({p["sample_rate"] for p in parts}) > 1:
        return None
    channels = max(p["waveform"].shape[1] for p in parts)
    waveforms = [p["waveform"].expand(-1, channels, -1) if p["waveform"].shape[1] == 1 else p["waveform"]
                 for p in parts]
    return {"waveform": torch.cat(waveforms, dim=-1), "sample_rate": parts[0]["sample_rate"]}


def extend_soundtrack(original: dict, generated: dict | None, crossfade_s: float = 0.25) -> dict:
    """The original audio while it lasts, then the generated audio of the shot (crossfaded)."""
    if generated is None:
        return original
    import comfy.audio

    sample_rate = int(generated["sample_rate"])
    target = generated["waveform"]
    source = original["waveform"][:1]
    if int(original["sample_rate"]) != sample_rate:
        source = comfy.audio.resample(source, int(original["sample_rate"]), sample_rate)
    if source.shape[1] != target.shape[1]:
        source = source[:, :1].expand(-1, target.shape[1], -1) if source.shape[1] < target.shape[1]             else source[:, :target.shape[1]]
    n = source.shape[-1]
    if n >= target.shape[-1]:
        return {"waveform": source, "sample_rate": sample_rate}
    fade = min(int(crossfade_s * sample_rate), n)
    head = source.clone()
    if fade:
        ramp = torch.linspace(1.0, 0.0, fade, dtype=head.dtype)
        head[..., n - fade:] = head[..., n - fade:] * ramp + target[:, :, n - fade:n].to(head.dtype) * (1 - ramp)
    return {"waveform": torch.cat([head, target[..., n:].to(head.dtype)], dim=-1), "sample_rate": sample_rate}


def frame_size(path: str) -> tuple[int, int]:
    width, height = InputImpl.VideoFromFile(path).get_dimensions()
    return height, width


# ─── Planner ──────────────────────────────────────────────────────────────

class LongShotPlanner(IO.ComfyNode):
    @classmethod
    def define_schema(cls) -> IO.Schema:
        return IO.Schema(
            node_id="SzandorLongShotPlanner",
            display_name="Long Shot Planner — MiniMax H3 (Szandor)",
            category="Szandor/Video",
            description="Plans a long local MiniMax H3 shot in segments and gives the workflow what the next "
            "segment needs. Pair it with Long Shot Collector at the end of the workflow.",
            inputs=[
                IO.String.Input(
                    "project",
                    default="long_shot",
                    tooltip="Name of the shot. Its segments are kept in output/szandor_long_shot/<project>/.",
                ),
                IO.Image.Input(
                    "image",
                    optional=True,
                    tooltip="Start image, anchored as the first frame of the first segment. Leave it "
                    "unconnected when the picture is only an identity reference (Reference to Video).",
                ),
                IO.String.Input(
                    "prompt",
                    multiline=True,
                    default="",
                    tooltip="Prompts of consecutive segments separated by a line '---'. A block can start "
                    "with a line 'time: 8.5' (its length in the finished shot, in seconds). Segments past the "
                    "last block reuse it. Not used when json_folder is set.",
                ),
                IO.Float.Input(
                    "total_duration",
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.5,
                    tooltip="Length of the shot in seconds. 0 = the sum of the segment times when every "
                    "segment has one (time: lines or json_folder), otherwise the audio length from audio_start.",
                ),
                IO.Float.Input(
                    "segment_seconds",
                    default=10.0,
                    min=2.0,
                    max=30.0,
                    step=0.5,
                    tooltip="Length of each generated clip, overlap included, for segments without their "
                    "own time. MiniMax H3 is trained on about 5 to 15 s.",
                ),
                IO.Combo.Input(
                    "overlap_frames",
                    options=OVERLAP_CHOICES,
                    default="39",
                    tooltip="Frames from the end of the shot so far anchored at the start of each next "
                    "clip. More frames keep the motion more continuous.",
                ),
                IO.Boolean.Input(
                    "audio_guide",
                    default=True,
                    tooltip="Anchor the connected audio in each segment, so the picture follows it "
                    "(lip sync for speech or singing, motion for music). Off: the audio is only the final "
                    "soundtrack.",
                ),
                IO.Audio.Input("audio", optional=True, tooltip="Speech, song or music for the shot."),
                IO.Float.Input(
                    "audio_start",
                    default=0.0,
                    min=0.0,
                    max=36000.0,
                    step=0.1,
                    optional=True,
                    tooltip="Where in the audio the shot starts, in seconds.",
                ),
                IO.String.Input(
                    "json_folder",
                    default="",
                    optional=True,
                    tooltip="Folder of .json files, one segment each in file-name order (1, 2, ... 10): "
                    '{"time": 6.5, "prompt": "..."}. time is the segment\'s length in the finished shot '
                    "(duration / seconds / czas, or end_time - start_time, also work); the generated clip is "
                    "longer by the overlap. Replaces the prompt above. Empty = use the prompt.",
                ),
            ],
            outputs=[
                IO.String.Output(display_name="prompt", tooltip="Prompt of the segment to generate now."),
                IO.Int.Output(display_name="length", tooltip="Frame count of the clip to generate (24 fps)."),
                IO.Image.Output(
                    display_name="guide_frames",
                    tooltip="Frames to anchor at frame 0 (Long Shot Guide does it for you); empty (None) "
                    "for a first segment without a start image.",
                ),
                IO.Audio.Output(
                    display_name="guide_audio",
                    tooltip="Audio to anchor at frame 0 with Add Guide for MiniMax H3; empty (None) when "
                    "there is nothing to anchor.",
                ),
                PLAN.Output(display_name="plan", tooltip="Connect to Long Shot Collector."),
                IO.Int.Output(display_name="segment_index"),
                IO.Int.Output(display_name="segment_count"),
                IO.String.Output(display_name="info"),
            ],
        )

    @classmethod
    def fingerprint_inputs(cls, project, json_folder="", **kwargs):
        # Run again whenever the saved segments or the json files change, even if no input did.
        found = []
        directory = project_dir(project)
        if os.path.isdir(directory):
            found += sorted((name, os.path.getsize(os.path.join(directory, name)))
                            for name in os.listdir(directory) if name.startswith("seg_"))
        if (json_folder or "").strip():
            try:
                found += [(path, os.stat(path).st_mtime_ns, os.stat(path).st_size) for path in json_files(json_folder)]
            except (OSError, ValueError) as exc:
                found.append(str(exc))
        return tuple(found)

    @classmethod
    def execute(cls, project, prompt, total_duration, segment_seconds, overlap_frames, audio_guide,
                image=None, audio=None, audio_start=0.0, json_folder="") -> IO.NodeOutput:
        if (json_folder or "").strip():
            blocks = read_json_segments(json_folder)
        else:
            blocks = split_timed_prompts(prompt)
        if not blocks:
            raise ValueError("Long Shot Planner needs a prompt (or json_folder).")
        prompts = [text for text, _ in blocks]
        keeps = [round(t * FPS) if t is not None else None for _, t in blocks]
        all_timed = all(k is not None for k in keeps)

        available = None
        if audio is not None:
            available = audio["waveform"].shape[-1] / int(audio["sample_rate"]) - audio_start
            if available <= 0:
                raise ValueError(f"audio_start ({audio_start:.2f}s) is past the end of the audio.")
        if total_duration > 0:
            total_frames = round(total_duration * FPS)
        elif all_timed:
            total_frames = sum(keeps)  # the segments' own times make the shot
        elif available is not None:
            total_frames = round(available * FPS)
        else:
            raise ValueError("Set total_duration, give every segment a time, or connect audio; the shot "
                             "length comes from one of them.")

        overlap = int(overlap_frames)
        segments = plan_segments(total_frames, round(segment_seconds * FPS), overlap, keeps)
        directory = project_dir(project)
        os.makedirs(directory, exist_ok=True)

        guide_with_audio = audio is not None and audio_guide
        previous = _digest("long-shot-v1", image[0] if image is not None else "no-start-image")
        for i, seg in enumerate(segments):
            seg["prompt"] = prompt_for(prompts, i)
            seg["audio"] = None
            if guide_with_audio:
                seg["audio"] = slice_audio(audio, audio_start + (seg["start"] - seg["overlap"]) / FPS,
                                           seg["length"] / FPS)
            previous = _digest(previous, seg["prompt"], seg["length"], seg["overlap"], seg["keep"],
                               seg["audio"]["waveform"] if seg["audio"] else "no-audio")
            seg["file"] = segment_path(directory, seg["index"], previous)

        soundtrack = None
        if audio is not None:
            soundtrack = slice_audio(audio, audio_start, sum(seg["keep"] for seg in segments) / FPS)

        todo = next((seg for seg in segments if not os.path.isfile(seg["file"])), None)
        if todo is None:
            # Nothing to generate: block the generation part of the workflow (silently, one blocker per
            # output: NodeOutput(block_execution=...) without values crashes ComfyUI 0.47), and let the
            # Collector hand the finished shot on, e.g. to post-processing.
            count = len(segments)
            info = (f"{os.path.basename(directory)}: the shot is already complete ({count} segments): "
                    f"{final_path(directory)}. Change the project name for a new shot, or delete segment "
                    "files in its folder to make them again.")
            logging.info("%s %s", LOG, info)
            plan = {
                "project": os.path.basename(directory),
                "directory": directory,
                "index": count,
                "count": count,
                "files": [seg["file"] for seg in segments],
                "soundtrack": soundtrack,
                "complete": True,
            }
            blocked = ExecutionBlocker(None)
            return IO.NodeOutput(blocked, blocked, blocked, blocked, plan, count, count, info)

        index = todo["index"] - 1
        done_files = [seg["file"] for seg in segments[:index]]
        if index == 0:
            guide_frames, tail_audio = (image[:1] if image is not None else None), None
        else:
            guide_frames, tail_audio = read_tail(done_files, todo["overlap"])
        # After the end of the connected audio, keep the generated sound going instead.
        guide_audio = todo["audio"] if guide_with_audio and todo["audio"] is not None else tail_audio

        plan = {
            "project": os.path.basename(directory),
            "directory": directory,
            "index": todo["index"],
            "count": len(segments),
            "overlap": todo["overlap"],
            "keep": todo["keep"],
            "length": todo["length"],
            "file": todo["file"],
            "files": [seg["file"] for seg in segments],
            "frame_size": frame_size(done_files[0]) if done_files else None,
            "soundtrack": soundtrack,
            "guide_frames": guide_frames,
            "guide_audio": guide_audio,
        }
        start_s, end_s = todo["start"] / FPS, (todo["start"] + todo["keep"]) / FPS
        total_s = sum(seg["keep"] for seg in segments) / FPS
        info = (f"{plan['project']}: segment {todo['index']}/{len(segments)}, {todo['length']} frames "
                f"({todo['overlap']} anchored from the previous segment), shot {start_s:.2f}-{end_s:.2f}s "
                f"of {total_s:.2f}s")
        logging.info("%s %s", LOG, info)
        return IO.NodeOutput(todo["prompt"], todo["length"], guide_frames, guide_audio, plan, todo["index"],
                             len(segments), info)


# ─── Guide ────────────────────────────────────────────────────────────────

class LongShotGuide(IO.ComfyNode):
    @classmethod
    def define_schema(cls) -> IO.Schema:
        return IO.Schema(
            node_id="SzandorLongShotGuide",
            display_name="Long Shot Guide — MiniMax H3 (Szandor)",
            category="Szandor/Video",
            description="Puts the planned guide of the current segment into one sampling pass: the guide "
            "frames are anchored at frame 0 (like Add Guide for MiniMax H3) and the guide audio is written into "
            "the latent's audio with a zero noise mask, so the sampler keeps it and the picture follows it. "
            "Use one per sampling pass, with that pass's AV latent; feed both outputs to that pass.",
            inputs=[
                IO.Conditioning.Input("positive"),
                IO.Latent.Input("latent", tooltip="The MiniMax H3 AV latent of this sampling pass."),
                PLAN.Input("plan"),
                IO.Vae.Input("vae", optional=True, tooltip="Video VAE, needed to anchor frames."),
                IO.Vae.Input("audio_vae", optional=True, tooltip="Audio VAE, needed to keep the guide audio."),
            ],
            outputs=[
                IO.Conditioning.Output(display_name="positive"),
                IO.Latent.Output(display_name="latent"),
            ],
        )

    @classmethod
    def execute(cls, positive, latent, plan, vae=None, audio_vae=None) -> IO.NodeOutput:
        frames, audio = plan.get("guide_frames"), plan.get("guide_audio")
        if frames is not None:
            if vae is None:
                raise ValueError("Long Shot Guide needs the video VAE to anchor the guide frames.")
            from comfy_extras.nodes_minimax_h3 import MiniMaxH3AddGuide

            # Image-only keyframe: some MiniMax H3 add-ons expect every keyframe to carry a video latent.
            positive = MiniMaxH3AddGuide.execute(positive=positive, latent=latent, frame_idx=0, vae=vae,
                                                 image=frames).result[0]
        if audio is not None:
            if audio_vae is None:
                raise ValueError("Long Shot Guide needs the audio VAE to keep the guide audio.")
            from comfy_extras.nodes_lt import LTXVConcatAVLatent
            from comfy_extras.nodes_minimax_h3 import _encode_ref_audio

            # Same as VAE Encode Audio -> Set Latent Noise Mask (0) -> Concat AV Latent: the audio is
            # kept where it exists, and any part of the clip it does not cover is generated.
            encoded, _ = _encode_ref_audio(audio_vae, audio)
            latent = LTXVConcatAVLatent.execute(
                video_latent=latent, audio_latent={"samples": encoded, "noise_mask": torch.zeros_like(encoded)}
            ).result[0]
        return IO.NodeOutput(positive, latent)


# ─── Collector ────────────────────────────────────────────────────────────

class LongShotCollector(IO.ComfyNode):
    @classmethod
    def define_schema(cls) -> IO.Schema:
        return IO.Schema(
            node_id="SzandorLongShotCollector",
            display_name="Long Shot Collector — MiniMax H3 (Szandor)",
            category="Szandor/Video",
            description="Saves the segment planned by Long Shot Planner, queues the workflow again for the "
            "next one, and joins the finished shot.",
            inputs=[
                PLAN.Input("plan"),
                # Lazy: when the shot is already complete nothing is generated or decoded.
                IO.Image.Input("images", lazy=True,
                               tooltip="Decoded frames of the generated clip, overlap included."),
                IO.Audio.Input("audio", optional=True, lazy=True, tooltip="Generated audio of the clip, if any."),
                IO.Combo.Input(
                    "soundtrack",
                    options=[SOUNDTRACK_ORIGINAL, SOUNDTRACK_GENERATED],
                    default=SOUNDTRACK_ORIGINAL,
                    tooltip="Sound of the finished shot: the audio connected to the Planner, or the audio "
                    "generated with each segment. Without audio on the Planner the generated audio is used.",
                ),
                IO.Boolean.Input(
                    "auto_continue",
                    default=True,
                    tooltip="Queue the workflow again until every segment is made. Turning it off on the "
                    "node also stops a running shot after the current segment.",
                ),
                IO.Float.Input(
                    "fps",
                    default=24.0,
                    min=1.0,
                    max=240.0,
                    step=1.0,
                    advanced=True,
                    tooltip="Frame rate of the images. Keep 24 unless the frames are interpolated before "
                    "this node.",
                ),
            ],
            outputs=[
                IO.Video.Output(display_name="video", tooltip="The shot so far; the whole shot when finished."),
                IO.Boolean.Output(display_name="finished"),
                IO.String.Output(display_name="info"),
                IO.Video.Output(
                    display_name="final_video",
                    tooltip="The whole shot, only once it is finished (also when the workflow is run again "
                    "on a complete shot); nothing while segments are still being made. Connect "
                    "post-processing (upscale, interpolation, saving) here so it runs once, on the whole shot.",
                ),
            ],
            is_output_node=True,
        )

    @classmethod
    def check_lazy_status(cls, plan, **kwargs):
        # A connected input not evaluated yet is None; an unconnected optional one is absent.
        if plan.get("complete"):
            return []
        return [name for name in ("images", "audio") if kwargs.get(name, MISSING) is None]

    @classmethod
    def execute(cls, plan, soundtrack, auto_continue, fps, images=None, audio=None) -> IO.NodeOutput:
        if plan.get("complete"):
            return cls.complete_shot(plan, soundtrack, fps)
        scale = fps / FPS
        overlap = round(plan["overlap"] * scale)
        keep = round(plan["keep"] * scale)
        if images.shape[0] <= overlap:
            raise ValueError(
                f"The clip has {images.shape[0]} frames but its first {overlap} are the anchored overlap; "
                "connect the decoded frames of the whole clip."
            )
        frames = images[overlap:overlap + keep].cpu()
        if frames.shape[0] < keep:
            logging.warning("%s segment %d has %d new frames, %d planned", LOG, plan["index"], frames.shape[0], keep)
        if plan["frame_size"] and tuple(frames.shape[1:3]) != tuple(plan["frame_size"]):
            height, width = plan["frame_size"]
            frames = comfy.utils.common_upscale(frames.movedim(-1, 1), width, height, "lanczos", "center").movedim(1, -1)

        frame_rate = Fraction(fps).limit_denominator(1000)
        clip_audio = None
        if audio is not None:
            clip_audio = slice_audio({"waveform": audio["waveform"][:1], "sample_rate": audio["sample_rate"]},
                                     overlap / fps, frames.shape[0] / fps)

        path = plan["file"]
        tmp = path[:-4] + ".tmp.mp4"
        InputImpl.VideoFromComponents(VideoComponents(images=frames, audio=clip_audio, frame_rate=frame_rate)).save_to(
            tmp, format=Types.VideoContainer.MP4, codec=Types.VideoCodec.H264, crf=12
        )
        os.replace(tmp, path)
        for stale in glob.glob(os.path.join(plan["directory"], f"seg_{plan['index']:03d}_*.mp4")):
            if os.path.normcase(stale) != os.path.normcase(path):
                os.remove(stale)

        done = [p for p in plan["files"] if os.path.isfile(p)]
        finished = len(done) == len(plan["files"])
        video = cls.join(plan, done, soundtrack, fps)
        shown = path
        if finished:
            video, shown = cls.save_final(plan, video)

        info = (f"{plan['project']}: segment {plan['index']}/{plan['count']} saved"
                + (f"; shot finished: {shown}" if finished else ""))
        logging.info("%s %s", LOG, info)
        ui = cls.report(plan, shown, finished=finished, auto_continue=auto_continue)
        return IO.NodeOutput(video, finished, info, video if finished else ExecutionBlocker(None), ui=ui)

    @classmethod
    def complete_shot(cls, plan, soundtrack, fps) -> IO.NodeOutput:
        """Run again on a complete shot: generate nothing, hand the finished shot on."""
        target = final_path(plan["directory"])
        if os.path.isfile(target):
            video = InputImpl.VideoFromFile(target)
        else:  # the joined file was deleted: join the segments again
            video, target = cls.save_final(plan, cls.join(plan, plan["files"], soundtrack, fps))
        info = (f"{plan['project']}: the shot is already complete ({plan['count']} segments): {target}. "
                "Change the project name for a new shot.")
        ui = cls.report(plan, target, finished=True, auto_continue=False, already=True)
        return IO.NodeOutput(video, True, info, video, ui=ui)

    @staticmethod
    def join(plan, done, soundtrack, fps):
        track = None
        if soundtrack == SOUNDTRACK_ORIGINAL and plan["soundtrack"] is not None:
            track = plan["soundtrack"]
            covered = track["waveform"].shape[-1] / int(track["sample_rate"])
            if covered < sum(InputImpl.VideoFromFile(p).get_frame_count() for p in done) / fps - 0.01:
                track = extend_soundtrack(track, join_audio([read_audio(p, fps) for p in done]))
        return InputImpl.VideoFromList([InputImpl.VideoFromFile(p) for p in done], track)

    @staticmethod
    def save_final(plan, video):
        target = final_path(plan["directory"])
        tmp = target[:-4] + ".tmp.mp4"
        video.save_to(tmp, format=Types.VideoContainer.MP4, codec=Types.VideoCodec.H264)
        os.replace(tmp, target)
        return InputImpl.VideoFromFile(target), target

    @staticmethod
    def report(plan, shown, finished, auto_continue, already=False):
        """UI message: a preview, and for web/long_shot.js whether to queue the next segment."""
        subfolder = os.path.relpath(os.path.dirname(shown), folder_paths.get_output_directory())
        return {
            "images": [{"filename": os.path.basename(shown), "subfolder": subfolder, "type": "output"}],
            "animated": [True],
            "szandor_long_shot": [{
                "project": plan["project"],
                "index": plan["index"],
                "count": plan["count"],
                "finished": finished,
                "already": already,
                "continue": bool(auto_continue and not finished),
            }],
        }


NODE_CLASS_MAPPINGS = {
    "SzandorLongShotPlanner": LongShotPlanner,
    "SzandorLongShotGuide": LongShotGuide,
    "SzandorLongShotCollector": LongShotCollector,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "SzandorLongShotPlanner": "Long Shot Planner — MiniMax H3 (Szandor)",
    "SzandorLongShotGuide": "Long Shot Guide — MiniMax H3 (Szandor)",
    "SzandorLongShotCollector": "Long Shot Collector — MiniMax H3 (Szandor)",
}
