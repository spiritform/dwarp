"""DWARP render engine: video -> stylized video, frame by frame, with optical-flow feedback.

The loop, per frame i:
  1. flow between source frames i-1 and i (RAFT, both directions)
  2. warp the previous *stylized* frame forward along that flow
  3. forward/backward consistency check -> mask of pixels the warp can be trusted for;
     everywhere else (occlusions, new content, off-screen) falls back to the raw source
  4. img2img from that blend, steered by ControlNets computed on the raw source frame
  5. save, and feed the result into frame i+1

Written from the idea of WarpFusion (Alex Spirin / Sxela) — no code taken from it.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field, asdict
from functools import partial
from pathlib import Path
from typing import Callable

import numpy as np
import torch
import torch.nn.functional as F

# On-disk scanning lives in modelscan, which imports no torch: listing a folder of LoRAs should
# not load CUDA. Re-exported here so everything that already imports them from the engine still can.
from modelscan import (EMBED_EXTS, embedding_family, embedding_files,  # noqa: F401
                       lora_family)
from PIL import Image, ImageOps


# ------------------------------------------------------------------ job description
@dataclass
class ControlSpec:
    kind: str            # depth | softedge | hed | scribble | openpose | canny | lineart
                         # | tile (the frame itself: refine / upscale)
    path: str            # ControlNet weights file
    weight: float = 1.0
    start: float = 0.0
    end: float = 1.0
    repo: str = ""       # Hugging Face repo to fetch `path` from on first use, when it isn't on disk yet
    # Where this net's hint comes from. Empty: the frame being painted, which is what a ControlNet
    # normally does. A clip instead, and it follows that -- READ by this net's detector, or handed
    # over as it is when the clip already IS the hint (drawn markers). Per net, so the depth can
    # follow the render while the pose follows a performance recorded once.
    src: str = ""
    drawn: bool = False  # the clip is the hint already: no detector runs on it
    loop: bool = False   # ... and runs again from its start when the render outlasts it

    def __post_init__(self):             # JSON sends 1.0 as 1; a single-net pipeline refuses an int weight
        self.weight, self.start, self.end = float(self.weight), float(self.start), float(self.end)


@dataclass
class RenderJob:
    video: str
    out_dir: str
    checkpoint: str
    family: str = "sd15"                 # sd15 | sd2 | sdxl | comfy (Comfy Cloud)
    prompt: str = ""
    negative: str = ""
    width: int = 512
    height: int = 512
    frame_start: int = 0                 # in extracted-frame units
    frame_end: int = -1                  # inclusive; -1 = to the end
    nth: int = 1                         # use every nth source frame
    source_frames: int = 0               # a still source lasts this many frames (0 = as long as it is)
    lora: str = ""                       # a LoRA file for the checkpoint ("" = none), at lora_weight
    lora_weight: float = 0.8
    # Style ref (IP-Adapter): a picture whose look steers every frame. style_only: only the layers that carry
    # style (InstantStyle), so its colours / strokes / mood come through without its content
    style_image: str = ""
    style_scale: float = 0.6
    # InstantStyle's style-only layers. The panel no longer offers it -- it took the colours but let
    # the look go -- so a new job is always style + content. Kept because an older run carries its
    # own value here, and replaying one has to give back what it gave the first time.
    style_only: bool = False
    # The decks: [left, right], a fader between them, and how many frames the crossfade button
    # takes to walk from one to the other. Empty = the one style_image, throughout.
    style_decks: list = field(default_factory=list)
    style_gains: list = field(default_factory=list)   # a Strength per deck, parallel to style_decks
    style_blend: int = 12
    style_mix: float = 0.0               # 0 all left, 1 all right
    style_mix_to: float = -1.0           # the button: where the fader is heading. -1 = sitting still
    ip_adapter: str = ""                 # the mode's IP-Adapter file; missing = fetched from ip_adapter_repo
    ip_adapter_repo: str = ""            # "repo::path/in/repo"
    image_encoder: str = ""              # its CLIP ViT-H image encoder (HF layout, one safetensors file)
    image_encoder_repo: str = ""
    embeddings_dir: list = field(default_factory=list)   # folders of textual-inversion embeddings (SD 1.5):
                                         # a file's name typed in a prompt loads it, as in A1111 / ComfyUI
    embed_weight: float = 1.0            # how loudly those embeddings speak. Not a LoRA weight: see
                                         # load_embeddings below for what the number actually does
    # Text -> Video: no clip. Frame 1 comes from the prompt alone, every later one from the previous
    # result moved by a camera (per clip frame; on twos a drawing moves `nth` frames' worth) and
    # repainted at `style`. 0 = video -> video.
    t2v_frames: int = 0
    init_image: str = ""                 # Image -> Video: frame 1 is this picture repainted at `style`, not
                                         # the prompt alone; ControlNet / DepthDiff read each frame's start
    camera: bool = False                 # video -> video with the camera in place of the flow: a still source
                                         # has no motion to follow, so what carries the paint forward is the
                                         # move below. The source frames still arrive one per frame, so the
                                         # stack is re-composited over every one of them.
    cam_zoom: float = 1.01               # scale per frame (>1 pushes in)
    cam_rotate: float = 0.0              # degrees per frame
    cam_x: float = 0.0                   # pan per frame, share of the width (+ = the image drifts right)
    cam_y: float = 0.0                   # share of the height (+ = down)
    cam_3d: bool = False                 # 3D (Disco / Deforum): the frame's depth lifts it into space, so the
                                         # camera moves through it with parallax. Zoom = dolly, Rotate = roll
    cam_yaw: float = 0.0                 # 3D: degrees per frame the camera turns (+ = right)
    cam_pitch: float = 0.0               # 3D: degrees per frame it tilts (+ = up)
    hold: int = 1                        # mp4: show each rendered frame this many times (on twos: nth 2, hold 2 —
                                         # 12 drawings a second, played at the clip's 24 fps)
    frame_lock: float = -1.0             # Frame Lock as the share it is in the panel (0 = later frames repaint at
                                         # the full Denoise, 1 = they only follow). style_next below is the same
                                         # thing as an absolute, and cannot be read back when Denoise starts at 0
                                         # -- a ramp from nothing into the style, which is how a transition begins.
    style: float = 0.75                  # img2img strength on the first frame
    style_next: float = -1               # strength on later frames; -1 = 0.65 * style. Lower keeps
                                         # more of the warped previous frame (less boiling)
    tile: int = 0                        # > 0: frames larger than this are denoised in overlapping tiles of
                                         # this size (refine / upscale: detail at the scale SD was trained at,
                                         # VRAM flat whatever the frame size). 0 = whole frame
    tile_overlap: int = 128
    steps: int = 20
    sampler: str = "dpmpp_2m"            # see SAMPLERS
    schedule: str = "karras"             # karras | normal | exponential | beta | trailing (what the sampler supports)
    cfg: float = 6.0
    seed: int = 0
    controlnets: list[ControlSpec] = field(default_factory=list)
    # flow feedback
    flow_blend: float = 1.0              # 1 = trust the warped stylized frame fully where consistent
    fresh: bool = False                  # "Boil": no warp, every frame repainted from its source at the
                                         # full style — strokes boil like hand-painted animation
    edge_pad: float = 0.0                # share of the long side mirrored onto every edge before diffusion and cropped
                                         # after: the model's "outside is black" lands in a margin that's thrown away,
                                         # so edges don't darken or smear over a long feedback run (~30% slower at 0.08)
    mask_dilate: int = 5                 # grow the "don't trust" regions a little (px)
    mask_blur: int = 3
    color_match: float = 0.5             # 0..1 pull colour stats toward the reference (fights drift)
    # A picture to take the colour from. Empty: the reference is the render's own first frame, which
    # is what this always did. A picture instead is a target that cannot itself drift -- frame 1 is
    # only ever whatever the model happened to make -- and it holds a long render's colour without
    # putting anything spatial back into the init, which is what Source mix cannot help doing.
    color_ref: str = ""
    diff: bool = False                   # differential diffusion: per-pixel strength from the trust
                                         # mask — trusted pixels get style_next, uncovered ones full style
    # DepthDiff: per-pixel strength from the source frame's luma or depth (0 = keep, 1 = full style)
    diff_source: str = "off"             # off | luma | depth
    diff_invert: bool = True             # dark / far areas repaint most
    diff_black: float = 0.0              # levels, 0..255
    diff_white: float = 255.0
    diff_gamma: float = 1.0
    diff_brightness: float = 0.0
    diff_contrast: float = 1.0
    diff_blur: int = 4                   # px
    diff_amount: float = 1.0             # scales the mask: <1 caps the repaint, >1 pushes it harder
    # prompt travel: [[source_frame, prompt], ...]; from each keyframe the render morphs into its
    # prompt over prompt_blend source frames (0 = hard cut). Empty = job.prompt throughout.
    prompt_keys: list = field(default_factory=list)
    prompt_blend: int = 12
    # Shape: a mask picture / video (white = the subject) that steers the render on its own, apart from the
    # clip. Mask frame N drives render frame N; a shorter mask holds its last frame.
    shape: str = ""
    shape_invert: bool = False           # black is the subject (a dark logo on white)
    shape_start: int = 0                 # the mask frame (its own numbering) render frame 1 uses: its In point, or
                                         # Single Frame's spot
    shape_end: int = -1                  # its Out point: later render frames hold it. -1 = the mask's last frame
    shape_loop: bool = False             # past Out, start again at In (a looping mask video: animated textures)
    # Motion (AnimateDiff, engine/animatediff.py): a motion module file instead of the warp; optional motion LoRA
    motion: str = ""
    motion_lora: str = ""
    motion_lora_weight: float = 1.0
    lcm_lora_weight: float = 0.8         # AnimateLCM's spatial LoRA on the checkpoint (AnimateLCM modules only)
    depth_model: str = "midas"           # depth for the depth ControlNet, DepthDiff and the 3D camera: midas | zip (ZipDepth, ~20x lighter)
    motion_context: bool = False        # smooth long clips: one pass, the motion model's 16-frame windows blended at every step
    shape_black: float = 0.0             # 3-point levels on the mask (0..255): black / white points, and the
    shape_white: float = 255.0           # midtone as a share of the way between them (0.5 = linear)
    shape_mid: float = 0.5
    shape_fit: str = "stretch"           # the mask into a frame of another shape: stretch (fill it, distorted) |
                                         # fit (whole, inside black bars) | fill (fills it, edges cropped)
    shape_blur: int = 0                  # px of softening on the mask's edges (0 = hard, as drawn)
    shape_opacity: float = 1.0           # fades the whole effect: black areas become grey (partly held); 0 = no mask
    shape_illusion: float = 0.0          # QR Code Monster at this weight: the scene's light and dark bend into the
    shape_qr_cn: str = ""                # mask (the "hidden shape" / illusion look); its file. 0 = off
    pose_clip: str = ""                  # a drawn skeleton to steer by: the pose hint comes from THIS
    pose_loop: bool = False              # ... and runs again from its start when the render outlasts it
    # A second clip the hints are read off, instead of the frame being painted. Two ways to read it:
    # DETECTED (live action -- the depth and pose nets run on it, so a performance recorded on camera
    # steers a render of something else), or handed over as it is (a drawn skeleton, which is what
    # pose_clip has always been). Per net, so depth can follow the frame while pose follows the take.
    guide_clip: str = ""
    guide_kinds: list[str] = field(default_factory=list)   # net kinds reading it; the rest read the frame
    guide_detect: bool = True            # False = the frames ARE the hint, no detector
    shape_cn: str = ""                   # the mode's depth ControlNet, for Pull
    shape_cn_repo: str = ""              # where it downloads from on first use, when missing
    shape_pull: float = 0.0              # the mask as a depth hint at this weight: something near where it's white
    shape_repaint: float = 0.0           # white repaints at the frame's strength (where it newly spreads: almost
                                         # fully), black holds at (1 - repaint) of it. Any shape, any animation
    shape_follow: float = 0.0            # Text / Image: the picture moves and scales with the mask (centre + size),
                                         # and the inside repaints enough to re-form there. One blob growing / moving
    shape_nudge: float = 0.0             # the outside of the mask darkened in each frame's start (Text -> Video frame 1 too)
    # Comfy Cloud (engine/cloud.py): nothing renders here, the job goes up and an mp4 comes back. The
    # fields keep their h3_ names: they are the reference-to-video inputs every one of these graphs takes,
    # and renaming them would orphan the job.json of every run made before the mode grew a second workflow.
    comfy_workflow: str = ""                      # which graph in engine/comfy/workflows.json; "" = the first
    comfy_tracks: str = ""                        # a tracks JSON from engine/tracks.py, for a motion-control graph
    comfy_strength: float = 1.0                   # how hard that motion pulls the picture, where the graph says
    comfy_fast: bool = False                      # the graph's fast recipe (fewer steps, a distill LoRA) where it has one
    comfy_write: bool = False                     # let the graph's own writer put the prompt together, from the pictures
    comfy_loop: bool = False                      # a flow closes the ring: one more journey, last picture back to the first
    h3_refs: list = field(default_factory=list)   # reference pictures, in <Picture 1>, <Picture 2> ... order
    h3_seconds: float = 5.0                       # clip length; H3 rounds up to 17n + 5 frames at 24 fps
    h3_sound: bool = True                         # keep H3's soundtrack in the mp4 (it is made either way)
    h3_video: str = ""                            # the source clip as a reference: <Video 1>, its sound <Audio 1>
    h3_trim: list = field(default_factory=list)   # [start, end] of that clip in seconds; H3 looks at 15 s at most
    # H3 takes up to three videos in its context, not one. The extra ones ride here as <Video 2> and
    # <Video 3>: a second look, a motion to borrow, or a colour mask saying which of them goes where.
    # h3_video stays the first of them, so every run made before this still renders.
    h3_videos: list = field(default_factory=list)  # more clips, in <Video 2..n> order
    h3_trims: list = field(default_factory=list)   # [start, end] per extra clip, [] for all of it
    # Denoise at the last frame, if it should climb (or fall) across the clip; -1 holds it still.
    style_end: float = -1.0
    # The shape of that move, as an exponent on the position through the clip. 1 is the straight
    # line. Below 1 the move happens early -- a first frame at full Denoise and a long subtle tail
    # after it -- above 1 it waits and happens late.
    style_shape: float = 1.0
    # Stop rather than fill the card: checked before the models load and at every frame, in GB of
    # VRAM in use across the whole machine. 0 turns it off. See engine/vram.py for why a reading
    # over the line is not enough on its own to stop a render.
    vram_ceiling: float = 0.0
    # A layer stack, topmost first: {path, mode, opacity, matte, black, mid, white, invert}. When
    # there is one it is flattened to a single clip before upload (engine/layers.py) and that clip
    # becomes <Video 1>, so the arrangement is in the pixels rather than in the prompt.
    layers: list = field(default_factory=list)

    @staticmethod
    def from_dict(d: dict) -> "RenderJob":
        d = dict(d)
        d["controlnets"] = [ControlSpec(**c) for c in d.get("controlnets", [])]
        return RenderJob(**d)


from engine import layers as layerlib   # noqa: E402  (pure stdlib + PIL, nothing heavy)
from engine import vram                 # noqa: E402  (asks the driver, imports nothing of its own)


# ------------------------------------------------------------------ frames
# A CACHE OF DECODED FRAMES, kept between runs.
#
# Every render used to decode its clip again from scratch, write the frames into its own folder,
# and then have sweep() bin them the moment it finished -- so the same seconds of ffmpeg were paid
# on every press of the button, and a Frame render paid for the WHOLE clip to use one of them.
# Layers made it worse: an overlay is read whole, so a 1400-frame video in the stack was decoded
# in full however few frames the render wanted.
#
# The frames live here instead, named by their ABSOLUTE number in the source. Nothing in a run
# owns them, so nothing sweeps them; a run gets hard links into this folder, which cost no bytes
# and let the run's own copy be deleted exactly as before. The cache fills SPARSELY -- whatever a
# render asked for is what gets kept -- so a Frame caches one frame and a full render caches the
# lot, and either way the next render of that clip at that size pays nothing.
#
# The key is the file, when it was last written, the size it is being decoded to and how it is
# fitted. Not the trim and not every-nth: those pick frames out of the same sequence.
FRAMES_CACHE = Path(__file__).resolve().parent.parent / "inputs" / ".frames"
CACHE_MAX_GB = 12.0                        # what the whole cache may take; oldest keys pruned first


def cache_key(video: str, width: int, height: int, fit: str) -> str:
    try:
        stamp = os.path.getmtime(video)
    except OSError:
        stamp = 0.0
    raw = f"{os.path.abspath(video)}|{stamp:.0f}|{width}x{height}|{fit}"
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:16]


_PRUNED = 0.0


def cache_prune(keep: Path | None = None) -> None:
    """Hold the cache under its ceiling, oldest key first. A key is a whole clip at one size, so
    they go in one piece rather than leaving a sequence with holes in it."""
    global _PRUNED
    if time.time() - _PRUNED < 120:          # walking it costs a stat per frame: not every layer
        return
    _PRUNED = time.time()
    try:
        keys = [d for d in FRAMES_CACHE.iterdir() if d.is_dir()]
    except OSError:
        return
    sized = []
    for d in keys:
        try:
            sized.append((max((f.stat().st_mtime for f in d.glob("*.jpg")), default=0),
                          sum(f.stat().st_size for f in d.glob("*.jpg")), d))
        except OSError:
            continue
    total = sum(s for _, s, _ in sized)
    for _, size, d in sorted(sized):
        if total <= CACHE_MAX_GB * 2 ** 30:
            return
        if keep and d == keep:
            continue
        shutil.rmtree(d, ignore_errors=True)
        total -= size


def cache_fill(job: RenderJob, want: list[int], cdir: Path) -> bool:
    """Decode the frames of `want` that are not in the cache yet, in as few passes as possible.

    One ffmpeg pass per CONTIGUOUS run of missing frames, seeking to its first (`-ss` before `-i`,
    a quarter-frame early so the seek cannot overshoot by one) and selecting the wanted ones out of
    what follows. A full render is one pass; a Frame is one pass over one frame."""
    missing = [f for f in want if not (cdir / f"{f:06d}.jpg").exists()]
    if not missing:
        return True
    whole = True
    fps = probe_fps(job.video)
    runs_: list[list[int]] = []
    for f in missing:
        if runs_ and f - runs_[-1][-1] <= max(1, job.nth):
            runs_[-1].append(f)
        else:
            runs_.append([f])
    cdir.mkdir(parents=True, exist_ok=True)
    for group in runs_:
        first, last = group[0], group[-1]
        # `n` restarts at 0 on the first frame the seek lands on, which is `first`, so the frame
        # being looked at is n + first. Without a frame rate there is nothing to seek by, and the
        # old whole-file scan is still correct -- only slower.
        pick = "+".join(rf"eq(n\,{f - first})" for f in group) if len(group) < 64 else                rf"not(mod(n\,{max(1, job.nth)}))"
        vf = f"select={pick}," + scale_vf(job.width, job.height, getattr(job, "fit", "stretch"))
        cmd = ["ffmpeg", "-v", "error", "-y"]
        if fps > 0:
            cmd += ["-ss", f"{max(0.0, (first - 0.25) / fps):.6f}"]
        else:
            vf = rf"select=gte(n\,{first})*lte(n\,{last})*({pick})," + scale_vf(
                job.width, job.height, getattr(job, "fit", "stretch"))
        cmd += ["-i", job.video, "-vf", vf, "-vsync", "vfr", "-q:v", "2",
                "-frames:v", str(len(group)), "-start_number", "0",
                str(cdir / "_new_%06d.jpg")]
        subprocess.run(cmd, check=False)
        got = sorted(cdir.glob("_new_*.jpg"))
        # What came back, in order, IS what was asked for -- but only if ALL of it came back. One
        # frame short and every name after the gap would be wrong, and a wrong frame cached under
        # a right-looking number is worse than no cache at all. Short means nothing is kept.
        if len(got) == len(group):
            for f, made in zip(group, got):
                try:
                    made.replace(cdir / f"{f:06d}.jpg")
                except OSError:
                    made.unlink(missing_ok=True)
                    whole = False
        else:
            whole = False
        for leftover in cdir.glob("_new_*.jpg"):
            leftover.unlink(missing_ok=True)
    return whole


def link_into(src: Path, dest: Path) -> None:
    """The cached frame, in the run's folder. A hard link, so the run can be swept without taking
    the cache with it and the bytes are only ever on disk once; a copy where links are refused."""
    if dest.exists():
        return
    try:
        os.link(src, dest)
    except OSError:
        shutil.copy2(src, dest)


_PROBED: dict[str, tuple[float, float, int]] = {}      # path -> (mtime, fps, frames)


def _probe(video: str) -> tuple[float, int]:
    """(frame rate, frame count), asked of ffprobe once per file. A clip is extracted a layer at a
    time and a render has several, so this is asked a dozen times for one press of the button."""
    try:
        stamp = os.path.getmtime(video)
    except OSError:
        return 0.0, 0
    hit = _PROBED.get(video)
    if hit and hit[0] == stamp:
        return hit[1], hit[2]
    got = (stamp, _probe_fps(video), _probe_length(video))
    _PROBED[video] = got
    return got[1], got[2]


def probe_fps(video: str) -> float:
    return _probe(video)[0]


def source_length(video: str) -> int:
    return _probe(video)[1]


def _probe_fps(video: str) -> float:
    import runs as rr
    rate = rr.probe_field(video, "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate") or "0/0"
    num, _, den = rate.partition("/")
    try:
        return float(num) / float(den or 1)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0


def _probe_length(video: str) -> int:
    """How many frames the file holds, so a window can be clipped to it rather than asking ffmpeg
    for frames that are not there."""
    import runs as rr
    for args in (("-select_streams", "v:0", "-show_entries", "stream=nb_frames"),
                 ("-select_streams", "v:0", "-count_packets", "-show_entries", "stream=nb_read_packets")):
        got = rr.probe_field(video, *args)
        try:
            if int(got) > 0:
                return int(got)
        except (TypeError, ValueError):
            continue
    secs, fps = rr.probe_field(video, "-show_entries", "format=duration"), _probe_fps(video)
    try:
        return max(0, int(float(secs) * fps))
    except (TypeError, ValueError):
        return 0


def extract_frames(job: RenderJob, dest: Path) -> list[Path]:
    """Source frames at render size, numbered from 0 in extracted-frame units. `job.video` may also be a
    folder of PNGs (Refine: a run's output frames), resized with Lanczos.

    `job.fit` (an attribute a caller may set on its own copy; stretch unless it does) is how a frame
    that is not the render's shape is brought to size. A layer asks for fill, so it keeps its shape
    and the overflow is cropped -- the same cover the flatten does."""
    dest.mkdir(parents=True, exist_ok=True)
    for old in dest.glob("*.jpg"):
        old.unlink()
    nth = max(1, job.nth)
    if Path(job.video).is_dir():
        pngs = sorted(Path(job.video).glob("*.png"))[job.frame_start * nth::nth]
        if job.frame_end >= 0:
            pngs = pngs[:job.frame_end - job.frame_start + 1]
        for k, f in enumerate(pngs):
            fit_image(Image.open(f).convert("RGB"), job.width, job.height,
                      getattr(job, "fit", "stretch")).save(dest / f"{k:06d}.jpg", quality=95)
        if not pngs:
            raise RuntimeError(f"no frames in {job.video}")
        return sorted(dest.glob("*.jpg"))
    # WHICH frames of the source this asks for, by absolute number. The window, on its every-nth.
    start = job.frame_start * nth
    total = source_length(job.video)
    last = job.frame_end * nth if job.frame_end >= 0 else (total - 1 if total else -1)
    fit = getattr(job, "fit", "stretch")
    if last >= 0:
        want = list(range(start, last + 1, nth))
        cdir = FRAMES_CACHE / cache_key(job.video, job.width, job.height, fit)
        try:
            if cache_fill(job, want, cdir):
                for k, f in enumerate(want):
                    link_into(cdir / f"{f:06d}.jpg", dest / f"{k:06d}.jpg")
                cache_prune(cdir)
                return sorted(dest.glob("*.jpg"))
        except OSError:
            pass                              # a cache that will not play is not a reason to fail
    # No end to the window and no length to give it one (an odd container, a probe that failed):
    # the old whole-file scan, which is always correct and only ever slower.
    end = "" if job.frame_end < 0 else rf"*lte(n\,{job.frame_end * nth})"
    vf = (rf"select=gte(n\,{start}){end}*not(mod(n\,{nth}))," 
          + scale_vf(job.width, job.height, fit))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", job.video, "-vf", vf, "-vsync", "vfr",
                    "-q:v", "2", "-start_number", "0", str(dest / "%06d.jpg")], check=True)
    frames = sorted(dest.glob("*.jpg"))
    if not frames:
        raise RuntimeError("ffmpeg extracted no frames — check the frame range")
    return frames


def scale_vf(w: int, h: int, fit: str = "stretch") -> str:
    """An ffmpeg -vf chain that brings a frame to w x h. stretch distorts it to fit (the default, and what
    footage shot for this clip wants); fit keeps its shape whole inside black bars; fill keeps its shape and
    crops what sticks out. A circle drawn square stays a circle under fit and fill."""
    if fit == "fit":
        return (f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black")
    if fit == "fill":
        return f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h}"
    return f"scale={w}:{h}:flags=lanczos"


def fit_image(im: Image.Image, w: int, h: int, fit: str = "stretch") -> Image.Image:
    """scale_vf for a still: the mask at w x h, stretched, fitted (black bars) or filled (cropped)."""
    if fit not in ("fit", "fill") or im.width * h == im.height * w:
        return im.resize((w, h), Image.LANCZOS)
    k = (min if fit == "fit" else max)(w / im.width, h / im.height)
    im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
    if fit == "fill":
        x, y = (im.width - w) // 2, (im.height - h) // 2
        return im.crop((x, y, x + w, y + h))
    out = Image.new(im.mode, (w, h), 0)                 # black = background, as it is everywhere else
    out.paste(im, ((w - im.width) // 2, (h - im.height) // 2))
    return out


def into(path: Path) -> Path:
    """A file's path with its folder made, returned so it can be saved straight into.

    A run folder holds only what the run actually wrote. Made up front, the folders were a list of
    everything a render *could* produce -- a job with no DepthDiff still got an empty control/diff,
    a single frame got the whole tree -- and a hundred throwaway runs is a hundred of those to read
    past. Made at the first write, an empty folder means the thing was never produced.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def shape_frames(job: RenderJob, dest: Path) -> list[Path]:
    """The Shape mask's frames: a picture (one frame), a folder of images, or a video (every nth frame from
    its start, at render size)."""
    src = Path(job.shape)
    if src.is_dir():
        return sorted(f for f in src.iterdir() if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"))[::max(1, job.nth)]
    if src.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        return [src]
    dest.mkdir(parents=True, exist_ok=True)
    vf = f"select=not(mod(n\\,{max(1, job.nth)}))," + scale_vf(job.width, job.height, job.shape_fit)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", vf, "-vsync", "vfr",
                    "-q:v", "2", "-start_number", "0", str(dest / "%06d.jpg")], check=True)
    frames = sorted(dest.glob("*.jpg"))
    if not frames:
        raise RuntimeError(f"no frames in the shape video {src.name}")
    return frames


def guide_frames(job: RenderJob, path: str, dest: Path) -> list[Path]:
    """The frames of the guidance clip, at render size.

    A ControlNet normally has its hint read off the frame being painted -- which means it follows
    whatever is already in the picture. Pointed at a second clip it follows THAT: live action with
    the detectors run on it (a performance recorded on camera steering a render of something else),
    or a drawn skeleton handed straight to the pose net. Same extraction as the Shape's, and for the
    same reason -- it is a second clip read alongside the render, not something derived from it.
    """
    src = Path(path)
    if src.is_dir():
        return sorted(f for f in src.iterdir()
                      if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"))[::max(1, job.nth)]
    if src.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        return [src]
    dest.mkdir(parents=True, exist_ok=True)
    # Filled, not fitted: a 16:9 performance steering a 1:1 render is centre-cropped to the frame,
    # the way the camera preview shows it. Fitting it would letterbox the pose into a band across
    # the middle and tell the net that nothing happens in the bars -- and the footage half of the
    # same take is cropped identically, so depth and pose cannot drift apart.
    vf = f"select=not(mod(n\\,{max(1, job.nth)}))," + scale_vf(job.width, job.height, "fill")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", vf, "-vsync", "vfr",
                    "-q:v", "2", "-start_number", "0", str(dest / "%06d.jpg")], check=True)
    frames = sorted(dest.glob("*.jpg"))
    if not frames:
        raise RuntimeError(f"no frames in the guidance clip {src.name}")
    return frames


def load_rgb(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("RGB"))


def to_tensor(img: np.ndarray, device) -> torch.Tensor:
    """HWC uint8 -> 1x3xHxW float 0..1"""
    return torch.from_numpy(img).permute(2, 0, 1).unsqueeze(0).float().div(255).to(device)


def to_image(t: torch.Tensor) -> Image.Image:
    arr = t.clamp(0, 1)[0].permute(1, 2, 0).mul(255).round().byte().cpu().numpy()
    return Image.fromarray(arr)


# Developer snapshots: every tenth frame's start and consistency mask, written full size into
# debug/. They are a tool for working on the warp itself, not something the page ever shows -- on a
# hundred-frame render that is ten pairs of PNGs, several times the size of the mp4 they sit next
# to. Off unless DWARP_DEBUG is set in the environment.
DEBUG = os.environ.get("DWARP_DEBUG", "").strip().lower() not in ("", "0", "no", "false")


# ------------------------------------------------------------------ optical flow
FLOW_MAX = 1024                          # long side RAFT measures at; the flow is scaled back up


class Flow:
    """RAFT-large from torchvision. flow(a, b)[p] = where pixel p of a moved to in b."""

    def __init__(self, device):
        from torchvision.models.optical_flow import Raft_Large_Weights, raft_large
        self.device = device
        self.model = raft_large(weights=Raft_Large_Weights.DEFAULT).eval().to(device)

    @torch.inference_mode()
    def __call__(self, a: torch.Tensor, b: torch.Tensor) -> torch.Tensor:
        h, w = a.shape[2:]
        # RAFT wants dims divisible by 8 and inputs in [-1, 1]; big frames are measured at FLOW_MAX
        k = min(1.0, FLOW_MAX / max(h, w))
        H, W = math.ceil(h * k / 8) * 8, math.ceil(w * k / 8) * 8
        pa = F.interpolate(a, (H, W), mode="bilinear", align_corners=False) * 2 - 1
        pb = F.interpolate(b, (H, W), mode="bilinear", align_corners=False) * 2 - 1
        flow = self.model(pa, pb, num_flow_updates=20)[-1]
        if (H, W) != (h, w):
            flow = F.interpolate(flow, (h, w), mode="bilinear", align_corners=False)
            flow[:, 0] *= w / W
            flow[:, 1] *= h / H
        return flow


def _grid(flow: torch.Tensor) -> torch.Tensor:
    """Sampling grid for grid_sample: identity + flow, in [-1, 1]."""
    _, _, h, w = flow.shape
    ys, xs = torch.meshgrid(torch.arange(h, device=flow.device), torch.arange(w, device=flow.device), indexing="ij")
    x = (xs + flow[0, 0]) / (w - 1) * 2 - 1
    y = (ys + flow[0, 1]) / (h - 1) * 2 - 1
    return torch.stack((x, y), dim=-1).unsqueeze(0)


def warp(img: torch.Tensor, flow_cur_to_prev: torch.Tensor) -> torch.Tensor:
    """Backward warp: pull each current-frame pixel from where it was in the previous frame."""
    return F.grid_sample(img, _grid(flow_cur_to_prev), mode="bilinear", padding_mode="border", align_corners=True)


def consistency(flow_bwd: torch.Tensor, flow_fwd: torch.Tensor) -> torch.Tensor:
    """1 where the warp is trustworthy. flow_bwd: cur->prev, flow_fwd: prev->cur.

    A pixel is consistent if going cur->prev->cur lands back where it started
    (Sundaram et al. 2010 threshold), and its source position is on screen."""
    _, _, h, w = flow_bwd.shape
    fwd_at = F.grid_sample(flow_fwd, _grid(flow_bwd), mode="bilinear", padding_mode="border", align_corners=True)
    round_trip = flow_bwd + fwd_at
    err = (round_trip ** 2).sum(1)
    mag = (flow_bwd ** 2).sum(1) + (fwd_at ** 2).sum(1)
    ok = err <= 0.01 * mag + 0.5
    g = _grid(flow_bwd)[0]
    on_screen = (g[..., 0].abs() <= 1) & (g[..., 1].abs() <= 1)
    return (ok & on_screen).float().unsqueeze(1)


def soften_mask(mask: torch.Tensor, dilate: int, blur: int) -> torch.Tensor:
    if dilate > 0:  # grow the untrusted (0) regions: erode the trusted ones
        k = dilate * 2 + 1
        mask = 1 - F.max_pool2d(1 - mask, k, stride=1, padding=dilate)
    if blur > 0:
        k = blur * 2 + 1
        mask = F.avg_pool2d(mask, k, stride=1, padding=blur, count_include_pad=False)
    return mask


def match_color(img: torch.Tensor, ref: torch.Tensor, amount: float,
                w: torch.Tensor | None = None, wref: torch.Tensor | None = None) -> torch.Tensor:
    """Per-channel mean/std transfer toward ref — cheap guard against feedback colour drift.
    With weights (a Shape mask: 1x1xHxW), the stats come from inside each frame's mask and the
    correction lands there only: a growing bright shape on black isn't read as the frame getting brighter."""
    if amount <= 0:
        return img

    def stats(x, k):
        if k is None:
            return x.mean((2, 3), keepdim=True), x.std((2, 3), keepdim=True) + 1e-5
        k = k.expand_as(x)
        n = k.sum((2, 3), keepdim=True).clamp(min=1e-3)
        mu = (x * k).sum((2, 3), keepdim=True) / n
        return mu, ((k * (x - mu) ** 2).sum((2, 3), keepdim=True) / n).sqrt() + 1e-5
    if w is not None and w.sum() < 16:
        return img                              # a (nearly) empty mask: nothing to measure
    if w is not None and wref is not None and wref.sum() < 16:
        return img
    # A reference picture has no mask of its own: it is measured whole, and the correction still
    # lands only inside this frame's mask.
    m, s = stats(img, w)
    rm, rs = stats(ref, wref)
    matched = ((img - m) / s * rs + rm).clamp(0, 1)
    return torch.lerp(img, matched, amount if w is None else amount * w)


def colour_ref(job, device, log=lambda s: None):
    """The picture the colour is taken from, or None for "the render's own first frame".

    Only its per-channel statistics are used, so it is measured small: a 256px copy has the same
    mean and very nearly the same spread as the original, and costs nothing to keep on the card for
    the whole render. Unreadable is not fatal -- the render falls back to what it did before.
    """
    if not getattr(job, "color_ref", "") or job.color_match <= 0:
        return None
    try:
        cr = Image.open(job.color_ref).convert("RGB")
        cr.thumbnail((256, 256), Image.LANCZOS)
        out = to_tensor(np.asarray(cr), device)
        log(f"colour from {Path(job.color_ref).name} at {job.color_match}")
        return out
    except (OSError, ValueError) as e:
        log(f"colour reference unreadable ({e}): falling back to frame 1")
        return None


# ------------------------------------------------------------------ DepthDiff mask
def gaussian_blur(m: torch.Tensor, radius: int) -> torch.Tensor:
    if radius <= 0:
        return m
    sigma = max(radius / 2.0, 0.1)
    x = torch.arange(radius * 2 + 1, dtype=m.dtype, device=m.device) - radius
    k = torch.exp(-x ** 2 / (2 * sigma ** 2))
    k = k / k.sum()
    m = F.pad(m, (radius, radius, radius, radius), mode="reflect")
    m = F.conv2d(m, k.view(1, 1, 1, -1))
    return F.conv2d(m, k.view(1, 1, -1, 1))


def diff_mask(img: torch.Tensor, job: "RenderJob") -> torch.Tensor:
    """1x3xHxW 0..1 image -> 1x1xHxW per-pixel strength share, shaped like the DepthDiff node."""
    m = (0.2126 * img[:, 0] + 0.7152 * img[:, 1] + 0.0722 * img[:, 2]).unsqueeze(1)
    if job.diff_invert:
        m = 1 - m
    b, w = job.diff_black / 255, job.diff_white / 255
    m = ((m - b) / max(w - b, 1e-4)).clamp(0, 1)
    if job.diff_gamma != 1:
        m = m.pow(1 / max(job.diff_gamma, 1e-4))
    m = ((m - 0.5) * job.diff_contrast + 0.5 + job.diff_brightness).clamp(0, 1)
    return (gaussian_blur(m, int(job.diff_blur)) * job.diff_amount).clamp(0, 1)


# ------------------------------------------------------------------ ControlNet hints
class Annotators:
    """Condition images from the raw source frame. Detectors load lazily and stay cached."""

    def __init__(self, device):
        self.device = device
        self._cache: dict = {}

    def _get(self, kind):
        if kind == "depth:zip" and kind not in self._cache:
            from engine.zipdepth import ZipDepthDetector
            self._cache[kind] = ZipDepthDetector(self.device)
        if kind == "openpose" and kind not in self._cache:
            # Body only, and built by hand rather than with from_pretrained: that classmethod fetches
            # and loads the hand and face models too -- ~300 MB of the ~500, and two more nets resident
            # -- and neither is wanted. Hand and face keypoints twitch frame to frame on stylized or
            # warped footage, and a skeleton that twitches is worse than no skeleton; holding a figure
            # still is the whole reason this net is here. Its own .to() would then trip over the two
            # that are None, so the body model is moved across on its own.
            from huggingface_hub import hf_hub_download
            from controlnet_aux.open_pose import Body, OpenposeDetector
            det = OpenposeDetector(Body(hf_hub_download("lllyasviel/Annotators", "body_pose_model.pth", token=False)))
            det.body_estimation.to(self.device)
            self._cache[kind] = det
        if kind not in self._cache:
            import controlnet_aux as ca
            if kind == "depth":
                det = ca.MidasDetector.from_pretrained("lllyasviel/Annotators")
            elif kind == "softedge":
                det = ca.PidiNetDetector.from_pretrained("lllyasviel/Annotators")
            elif kind == "hed":                  # the SD 2.1 edge ControlNet was trained on HED maps
                det = ca.HEDdetector.from_pretrained("lllyasviel/Annotators")
            elif kind == "scribble":             # the loose end of the edge family: pidinet, thresholded
                det = ca.PidiNetDetector.from_pretrained("lllyasviel/Annotators")
            elif kind == "lineart":
                det = ca.LineartDetector.from_pretrained("lllyasviel/Annotators")
            elif kind == "canny":
                det = ca.CannyDetector()
            else:
                raise ValueError(f"unknown control kind {kind}")
            if hasattr(det, "to"):
                det = det.to(self.device)
            self._cache[kind] = det
        return self._cache[kind]

    def __call__(self, kind: str, img: np.ndarray, depth_model: str = "midas") -> Image.Image:
        h, w = img.shape[:2]
        if kind == "tile":                       # no detector: the tile net reads the frame as it is
            return Image.fromarray(img)
        if kind == "depth" and depth_model == "zip":   # runs at its own fixed size, returns h x w
            return self._get("depth:zip")(img)
        det = self._get(kind)
        res = min(h, w)
        if kind == "canny":
            out = det(Image.fromarray(img), low_threshold=100, high_threshold=200,
                      detect_resolution=res, image_resolution=res)
        elif kind in ("softedge", "hed", "scribble"):
            # Same detector for soft edge and scribble; scribble=True thresholds it down to a few
            # thick strokes, which is the whole difference between following an outline and
            # following a gesture.
            out = det(Image.fromarray(img), detect_resolution=res, image_resolution=res,
                      safe=True, **({"scribble": True} if kind == "scribble" else {}))
        else:
            out = det(Image.fromarray(img), detect_resolution=res, image_resolution=res)
        return out.resize((w, h), Image.BICUBIC)


# ------------------------------------------------------------------ diffusion
# xinsir's ControlNet Union (ProMax) for SDXL: one network, many condition types, selected per
# image by index. The files ship without a config and diffusers can't infer one, so it lives here.
UNION_CONFIG = dict(
    act_fn="silu", addition_embed_type="text_time", addition_embed_type_num_heads=64,
    addition_time_embed_dim=256, attention_head_dim=[5, 10, 20], block_out_channels=[320, 640, 1280],
    conditioning_channels=3, conditioning_embedding_out_channels=[16, 32, 96, 256],
    controlnet_conditioning_channel_order="rgb", cross_attention_dim=2048,
    down_block_types=["DownBlock2D", "CrossAttnDownBlock2D", "CrossAttnDownBlock2D"],
    downsample_padding=1, flip_sin_to_cos=True, freq_shift=0, global_pool_conditions=False,
    in_channels=4, layers_per_block=2, mid_block_scale_factor=1, norm_eps=1e-5, norm_num_groups=32,
    projection_class_embeddings_input_dim=2816, resnet_time_scale_shift="default",
    transformer_layers_per_block=[1, 2, 10], use_linear_projection=True, num_control_type=8)
UNION_MODE = {"openpose": 0, "depth": 1, "softedge": 2, "scribble": 2, "canny": 3, "lineart": 3,
              "tile": 6, "shape": 1}   # shape = a mask read as depth


# SSD-1B (Segmind's distilled SDXL; SDXL Flash Mini is built on it): same channels and ControlNet
# hookup points as SDXL, but fewer transformer layers and a mid block without attention.
# diffusers' single-file loader assumes the full SDXL layout, so the UNet is built from this.
SSD1B_UNET_CONFIG = dict(
    addition_embed_type="text_time", addition_time_embed_dim=256, attention_head_dim=[5, 10, 20],
    block_out_channels=[320, 640, 1280], cross_attention_dim=2048,
    down_block_types=["DownBlock2D", "CrossAttnDownBlock2D", "CrossAttnDownBlock2D"],
    up_block_types=["CrossAttnUpBlock2D", "CrossAttnUpBlock2D", "UpBlock2D"],
    mid_block_type="UNetMidBlock2D", projection_class_embeddings_input_dim=2816, sample_size=128,
    transformer_layers_per_block=[[1], [2, 2], [4, 4]],
    reverse_transformer_layers_per_block=[[4, 4, 10], [2, 1, 1], 1], use_linear_projection=True)


def _header(path: str) -> bytes:
    with open(path, "rb") as f:
        n = int.from_bytes(f.read(8), "little")
        return f.read(n)


def is_union(path: str) -> bool:
    """A Union ControlNet has a control_add_embedding."""
    return b'"control_add_embedding.' in _header(path)


def is_ssd1b(path: str) -> bool:
    """Full SDXL has middle_block.0/1/2 (resnet, attention, resnet); SSD-1B only the first."""
    h = _header(path)
    return b'"model.diffusion_model.middle_block.0.' in h and b'"model.diffusion_model.middle_block.1.' not in h


def load_ssd1b_unet(path: str, dtype):
    from diffusers import UNet2DConditionModel
    from diffusers.loaders.single_file_utils import convert_ldm_unet_checkpoint
    from safetensors.torch import load_file
    sd = {k: v for k, v in load_file(path).items() if k.startswith("model.diffusion_model.")}
    with torch.device("meta"):
        unet = UNet2DConditionModel(**SSD1B_UNET_CONFIG)
    sd = convert_ldm_unet_checkpoint(sd, unet.config)
    unet.load_state_dict({k: v.to(dtype) for k, v in sd.items()}, strict=True, assign=True)
    return unet.eval()


def load_union(path: str, dtype):
    from diffusers import ControlNetUnionModel
    from safetensors.torch import load_file
    with torch.device("meta"):
        net = ControlNetUnionModel(**UNION_CONFIG)
    net.load_state_dict({k: v.to(dtype) for k, v in load_file(path).items()}, strict=True, assign=True)
    return net.eval()


# Samplers: diffusers class + fixed kwargs, and the noise schedules each supports (first = its default).
SAMPLERS = {
    "dpmpp_2m":     ("DPMSolverMultistepScheduler", {}, ("karras", "normal", "exponential", "beta", "trailing")),
    "dpmpp_2m_sde": ("DPMSolverMultistepScheduler", {"algorithm_type": "sde-dpmsolver++"},
                     ("karras", "normal", "exponential", "beta", "trailing")),
    "euler":        ("EulerDiscreteScheduler", {}, ("karras", "normal", "exponential", "beta", "trailing")),
    "euler_a":      ("EulerAncestralDiscreteScheduler", {}, ("normal", "trailing")),
    "unipc":        ("UniPCMultistepScheduler", {}, ("karras", "normal", "exponential", "beta", "trailing")),
    "ddim":         ("DDIMScheduler", {}, ("normal", "trailing")),
    "heun":         ("HeunDiscreteScheduler", {}, ("karras", "normal", "exponential", "beta", "trailing")),
    "lcm":          ("LCMScheduler", {}, ("normal", "trailing")),
}
SCHEDULE_KW = {"karras": {"use_karras_sigmas": True}, "exponential": {"use_exponential_sigmas": True},
               "beta": {"use_beta_sigmas": True}, "trailing": {"timestep_spacing": "trailing"}, "normal": {}}


def make_scheduler(base_config: dict, sampler: str, schedule: str):
    """A fresh scheduler for this render from the model's own config (so v-prediction etc. carry over);
    swapping it never reloads the model. An unknown sampler falls back to DPM++ 2M, an unsupported
    schedule to the sampler's first."""
    import diffusers
    cls, fixed, schedules = SAMPLERS.get(sampler, SAMPLERS["dpmpp_2m"])
    kw = SCHEDULE_KW[schedule if schedule in schedules else schedules[0]]
    # the stored config carries the load-time spacing (Karras on): clear every spacing flag first, or
    # Exponential / Beta would ask for two at once
    base = {**base_config, "use_karras_sigmas": False, "use_exponential_sigmas": False, "use_beta_sigmas": False}
    return getattr(diffusers, cls).from_config(base, **fixed, **kw)


def camera_move(img: torch.Tensor, job: RenderJob) -> torch.Tensor:
    """Text -> Video's motion: the previous frame zoomed / rotated / panned by the camera, for as many
    clip frames as one drawing spans (nth). Edges reflect instead of going black."""
    n = max(1, job.nth)
    zoom, ang = job.cam_zoom ** n, math.radians(job.cam_rotate * n)
    tx, ty = -2 * job.cam_x * n, -2 * job.cam_y * n          # grid units: the image moves the other way
    c, s_ = math.cos(ang) / zoom, math.sin(ang) / zoom
    theta = torch.tensor([[c, -s_, tx], [s_, c, ty]], dtype=img.dtype, device=img.device)[None]
    grid = F.affine_grid(theta, list(img.shape), align_corners=False)
    return F.grid_sample(img, grid, mode="bicubic", padding_mode="reflection", align_corners=False).clamp(0, 1)


def shape_follow(img: torch.Tensor, prev: torch.Tensor, cur: torch.Tensor, amount: float) -> torch.Tensor:
    """Move img the way the Shape mask moved from prev to cur: its centre and size (image moments), so
    what was painted on the shape travels and grows with it. amount 0..1 = how far along."""
    _, _, h, w = cur.shape
    ys = torch.linspace(-1, 1, h, device=cur.device)[:, None]
    xs = torch.linspace(-1, 1, w, device=cur.device)[None, :]

    def moments(m):
        a = m[0, 0].sum()
        return a, (m[0, 0] * xs).sum() / a, (m[0, 0] * ys).sum() / a
    a0, x0, y0 = moments(prev)
    a1, x1, y1 = moments(cur)
    if a0 < 1 or a1 < 1:                        # an empty mask: nothing to follow
        return img
    k = float((a1 / a0).sqrt()) ** amount      # size ratio
    x1, y1 = x0 + (x1 - x0) * amount, y0 + (y1 - y0) * amount
    # each output point samples where it was before the move: prev centre + (p - new centre) / k
    theta = torch.tensor([[1 / k, 0, float(x0 - x1 / k)], [0, 1 / k, float(y0 - y1 / k)]],
                         dtype=img.dtype, device=img.device)[None]
    grid = F.affine_grid(theta, list(img.shape), align_corners=False)
    return F.grid_sample(img, grid, mode="bicubic", padding_mode="reflection", align_corners=False).clamp(0, 1)


CAM_KEYS = ("cam_zoom", "cam_rotate", "cam_x", "cam_y", "cam_yaw", "cam_pitch", "cam_3d")   # Live can change
CAM_EASE = 0.25                          # Live camera: share of the way to a new value per frame (~90% in 8)
CAM_FOV = 50.0                           # 3D camera: horizontal field of view, degrees
CAM_NEAR, CAM_FAR = 1.0, 6.0             # depth range the MiDaS map spans (nearest = 1): far / near = parallax
CAM_REF = 2.0                            # the depth where Zoom and Pan match the 2D camera's amounts


def camera_move_3d(img: torch.Tensor, disparity: torch.Tensor, job: RenderJob) -> torch.Tensor:
    """3D Text -> Video: each pixel of the previous frame placed at its depth (MiDaS: 1 = near), the
    camera moved / turned, the frame projected back. Near things slide and grow faster than far ones.
    Backward: every new pixel takes the depth found at its own spot (as Deforum does), so no holes."""
    n = max(1, job.nth)
    _, _, h, w = img.shape
    dev, dt = img.device, torch.float32
    z = 1.0 / (disparity.to(dt).clamp(0, 1) * (1 / CAM_NEAR - 1 / CAM_FAR) + 1 / CAM_FAR)   # 1xHxW-ish
    fx = 1.0 / math.tan(math.radians(CAM_FOV) / 2)
    fy = fx * w / h
    ys, xs = torch.meshgrid((torch.arange(h, device=dev, dtype=dt) + 0.5) / h * 2 - 1,
                            (torch.arange(w, device=dev, dtype=dt) + 0.5) / w * 2 - 1, indexing="ij")
    z = z.reshape(h, w)
    p = torch.stack([xs * z / fx, ys * z / fy, z], -1)                     # HxWx3, the new camera's view
    r, yw, pt = (math.radians(a * n) for a in (job.cam_rotate, job.cam_yaw, job.cam_pitch))
    rz = torch.tensor([[math.cos(r), -math.sin(r), 0], [math.sin(r), math.cos(r), 0], [0, 0, 1]], dtype=dt)
    ry = torch.tensor([[math.cos(yw), 0, math.sin(yw)], [0, 1, 0], [-math.sin(yw), 0, math.cos(yw)]], dtype=dt)
    rx = torch.tensor([[1, 0, 0], [0, math.cos(pt), -math.sin(pt)], [0, math.sin(pt), math.cos(pt)]], dtype=dt)
    rot = (ry @ rx @ rz).to(dev)
    # + zoom = the camera moves forward; + pan = the image drifts right / down, so the camera goes the other way
    t = torch.tensor([-2 * job.cam_x * n * CAM_REF / fx, -2 * job.cam_y * n * CAM_REF / fy,
                      (job.cam_zoom ** n - 1) * CAM_REF], dtype=dt, device=dev)
    q = p @ rot.T + t                                                        # the same points, old camera
    qz = q[..., 2].clamp(min=0.05)
    grid = torch.stack([fx * q[..., 0] / qz, fy * q[..., 1] / qz], -1)[None].to(img.dtype)
    return F.grid_sample(img, grid, mode="bicubic", padding_mode="reflection", align_corners=False).clamp(0, 1)


def tile_spans(length: int, tile: int, overlap: int) -> list[int]:
    """Start offsets of tiles covering `length`, evenly spread, neighbours sharing >= `overlap`."""
    if length <= tile:
        return [0]
    n = math.ceil((length - overlap) / (tile - overlap))
    return [round(k * (length - tile) / (n - 1) / 8) * 8 for k in range(n)]


def tile_weight(h: int, w: int, y: int, x: int, H: int, W: int, overlap: int, device) -> torch.Tensor:
    """1x1xhxw feather for a tile at (y, x) in an HxW frame: ramps over `overlap` on inner edges only."""
    def ramp(n, lo_edge, hi_edge):
        r = torch.ones(n, device=device)
        o = min(overlap, n // 2)
        up = (torch.arange(o, device=device) + 0.5) / o
        if not lo_edge:
            r[:o] = up
        if not hi_edge:
            r[n - o:] = torch.minimum(r[n - o:], up.flip(0))
        return r
    wy, wx = ramp(h, y == 0, y + h >= H), ramp(w, x == 0, x + w >= W)
    return (wy[:, None] * wx[None, :])[None, None]


def fetch_missing(job: RenderJob, log) -> None:
    """Models that download on first use (DWARP installs without them): a ControlNet with a `repo` and no
    file yet is fetched into its folder once, then it's just there."""
    for c in job.controlnets:
        p = Path(c.path)
        if c.repo and not p.is_file():
            from huggingface_hub import hf_hub_download
            log(f"downloading {p.name} from {c.repo} (first use, once)…")
            t = time.time()
            hf_hub_download(c.repo, p.name, local_dir=str(p.parent), token=False)
            log(f"downloaded {p.name} ({p.stat().st_size / 1e6:.0f} MB) in {time.time() - t:.0f}s")


def fetch_known(job: RenderJob, log, progress=None) -> None:
    """Everything this job needs that DWARP knows how to fetch (downloads.py: checkpoint, ControlNets, QR Code
    Monster, Motion's module + AnimateLCM LoRA), downloaded and checksummed before anything loads."""
    import downloads
    want = [job.checkpoint, *(c.path for c in job.controlnets), job.shape_qr_cn, job.motion]
    if job.motion and "lcm" in Path(job.motion).name.lower():   # AnimateLCM: its spatial LoRA too
        from engine.animatediff import animatelcm_lora
        if not animatelcm_lora(job.motion):
            want.append(str(Path(__file__).resolve().parents[1] / "models" / "loras" / "AnimateLCM_sd15_t2v_lora.safetensors"))
    for path in dict.fromkeys(w for w in want if w and downloads.missing(w)):
        name, last = Path(path).name, [0.0]

        def tick(done, total, name=name, last=last):  # the status line, a few times a second at most
            if progress and time.time() - last[0] > 0.5:
                last[0] = time.time()
                progress("downloading", 0, 0, f"downloading {name} · {done / 1e9:.1f} / {total / 1e9:.1f} GB (first use)")
        downloads.fetch(path, log, tick)


def fetch_file(path: str, repo: str, log) -> None:
    """A model file that downloads on first use: `repo` is "hf-repo::path/in/repo", saved as `path`."""
    p = Path(path)
    if p.is_file() or not repo:
        return
    import shutil
    from huggingface_hub import hf_hub_download
    rid, rfile = repo.split("::")
    log(f"downloading {p.name} from {rid} (first use, once)…")
    t = time.time()
    got = hf_hub_download(rid, rfile, token=False)
    p.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(got, p)
    log(f"downloaded {p.name} ({p.stat().st_size / 1e6:.0f} MB) in {time.time() - t:.0f}s")


# Style ref: which attention layers get the picture. None = all of them (content and style).
STYLE_LAYERS = {"sdxl": {"up": {"block_0": [0.0, 1.0, 0.0]}},    # InstantStyle's style block
                "sd15": {"up": {"block_1": [0.0, 1.0, 0.0]}}}


def style_embeds(pipe, job: RenderJob, device, log, pictures: list | None = None):
    """The job's style ref, ready to pass to every call as ip_adapter_image_embeds (None = no style ref).
    The IP-Adapter stays loaded between jobs; the image encoder only visits the GPU to encode the picture.

    `pictures` encodes a whole list in that one visit and returns {picture: embeds} -- image travel
    needs every cue, and the encoder is 1.2 GB to move each way."""
    cur = getattr(pipe, "_dwarp_ipa", "")
    if not job.style_image:
        if cur:
            pipe.unload_ip_adapter()
            pipe._dwarp_ipa = ""
        return {} if pictures is not None else None
    if cur != job.ip_adapter:
        from transformers import CLIPImageProcessor, CLIPVisionConfig, CLIPVisionModelWithProjection
        from safetensors.torch import load_file
        if cur:
            pipe.unload_ip_adapter()
        fetch_file(job.ip_adapter, job.ip_adapter_repo, log)
        fetch_file(job.image_encoder, job.image_encoder_repo, log)
        t = time.time()
        if _CACHE.get("img_enc_path") != job.image_encoder:
            cfg = CLIPVisionConfig(hidden_size=1280, intermediate_size=5120, num_hidden_layers=32, num_attention_heads=16,
                                   patch_size=14, image_size=224, projection_dim=1024, hidden_act="gelu")
            enc = CLIPVisionModelWithProjection(cfg)
            enc.load_state_dict(load_file(job.image_encoder), strict=False)
            _CACHE["img_enc"], _CACHE["img_enc_path"] = enc.to(torch.float16).eval(), job.image_encoder
        pipe.image_encoder, pipe.feature_extractor = _CACHE["img_enc"], CLIPImageProcessor()
        ipa = Path(job.ip_adapter)
        pipe.load_ip_adapter(str(ipa.parent), subfolder="", weight_name=ipa.name, image_encoder_folder=None)
        pipe._dwarp_ipa = job.ip_adapter
        log(f"style ref: {ipa.stem} loaded in {time.time() - t:.1f}s")
    layers = STYLE_LAYERS.get(job.family) if job.style_only else None
    pipe.set_ip_adapter_scale(_scaled(layers, job.style_scale) if layers else job.style_scale)
    want = list(dict.fromkeys(pictures if pictures is not None else [job.style_image]))
    # The encoder is 1.2 GB each way and this can happen mid-render, so the pool is cleared first:
    # 1.2 GB of parameters carved in among a frame's own allocations leaves holes that cannot be
    # given back, and a render that swaps records all afternoon watches the gauge climb for it.
    # Every picture wanted goes through in the one visit, however many that is.
    torch.cuda.empty_cache()
    enc = pipe.image_encoder.to(device)
    try:
        out = {pic: pipe.prepare_ip_adapter_image_embeds(
            ip_adapter_image=Image.open(pic).convert("RGB"), ip_adapter_image_embeds=None, device=device,
            num_images_per_prompt=1, do_classifier_free_guidance=job.cfg > 1) for pic in want}
    finally:
        enc.to("cpu")                           # ~1.2 GB back for the frames, encoded or not
        torch.cuda.empty_cache()
    r = vram.reading()
    log(f"style ref {', '.join(Path(p).name for p in want)} at {job.style_scale}"
        + (" (style only)" if layers else "") + (f" — {r[0]:.1f}/{r[1]:.1f} GB" if r else ""))
    return out if pictures is not None else out[job.style_image]


def _scaled(layers, k: float):
    """STYLE_LAYERS with every weight times k."""
    if isinstance(layers, dict):
        return {n: _scaled(v, k) for n, v in layers.items()}
    if isinstance(layers, list):
        return [v * k for v in layers]
    return layers * k


def cn_config(job: RenderJob, c: ControlSpec) -> dict:
    """The diffusers layout a single-file ControlNet needs, when it can't be guessed from the file.
    SD 2.1 nets: diffusers would guess SD 1.5; thibaud's diffusers repo carries the 2.1 layout (same for all
    his nets). QR Code Monster: its header sends diffusers to a config that doesn't exist; it's a standard
    SD 1.5 / SDXL ControlNet, so a standard layout of that family."""
    if job.family == "sd2":
        return {"config": "thibaud/controlnet-sd21-depth-diffusers"}
    if c.kind == "qr":
        return {"config": "diffusers/controlnet-canny-sdxl-1.0" if job.family == "sdxl" else "lllyasviel/control_v11p_sd15_canny"}
    return {}


def load_pipeline(job: RenderJob, device, dtype=torch.float16):
    from diffusers import ControlNetModel, DPMSolverMultistepScheduler

    paths = list(dict.fromkeys(c.path for c in job.controlnets))
    union = len(paths) == 1 and is_union(paths[0])
    # disable_mmap: memory-mapping multi-GB checkpoints crashes the process on Windows with an
    # access violation (seen with 7 GB SDXL files on a busy HDD); a plain read into RAM doesn't.
    nets = [load_union(paths[0], dtype)] if union else \
        [ControlNetModel.from_single_file(c.path, torch_dtype=dtype, disable_mmap=True,
                                          **cn_config(job, c))
         for c in job.controlnets]
    import diffusers
    # No ControlNets = plain img2img: lighter and faster, structure comes from the flow warp alone.
    name = "StableDiffusionXLControlNetUnionImg2ImgPipeline" if union else \
           {("sdxl", True): "StableDiffusionXLControlNetImg2ImgPipeline",
            ("sdxl", False): "StableDiffusionXLImg2ImgPipeline",
            ("sd15", True): "StableDiffusionControlNetImg2ImgPipeline",
            ("sd15", False): "StableDiffusionImg2ImgPipeline"}[("sdxl" if job.family == "sdxl" else "sd15", bool(nets))]
    Pipe = getattr(diffusers, name)
    kwargs = dict(torch_dtype=dtype, disable_mmap=True)
    if nets:
        kwargs["controlnet"] = nets if len(nets) != 1 else nets[0]
    if job.family != "sdxl":
        kwargs.update(safety_checker=None, requires_safety_checker=False)
    elif is_ssd1b(job.checkpoint):
        kwargs["unet"] = load_ssd1b_unet(job.checkpoint, dtype)
    if job.family == "sd2":
        from models import sd2_prediction
        # Stability took its SD 2.1 repos off the Hub: the architecture configs come from the community
        # mirror (512 base / 768-v).
        v = sd2_prediction(Path(job.checkpoint)) == "v_prediction"
        kwargs["config"] = "sd2-community/stable-diffusion-2-1" if v else "sd2-community/stable-diffusion-2-1-base"
    from models import loadable_checkpoint   # a .ckpt is converted once to safetensors; see the helper
    source = loadable_checkpoint(job.checkpoint)
    pipe = Pipe.from_single_file(source, **kwargs)
    extra = {}
    if job.family == "sd2":                     # 768 models predict v, 512 base models noise (models.py)
        from models import sd2_prediction
        extra["prediction_type"] = sd2_prediction(Path(job.checkpoint))
    pipe.scheduler = DPMSolverMultistepScheduler.from_config(pipe.scheduler.config, use_karras_sigmas=True, **extra)
    pipe._dwarp_scheduler_config = dict(pipe.scheduler.config)   # make_scheduler starts from this each render
    pipe.set_progress_bar_config(disable=True)
    if job.family != "sdxl":
        pipe.to(device)
    else:
        # 12 GB budget: UNet + ControlNets + VAE stay resident (~7.8 GB fp16); the two text
        # encoders (1.6 GB) live on the CPU and visit the GPU once per job (see encode_prompts).
        # Tiled VAE keeps the fp32-upcast decode from spiking. Spilling into shared memory
        # (the Windows driver does that silently) made frames 3-4x slower.
        for part in (pipe.unet, getattr(pipe, "controlnet", None), pipe.vae):   # text encoders stay on the CPU
            if part is not None:
                part.to(device)
        pipe.vae.enable_tiling()
        torch.cuda.empty_cache()
    return pipe


def load_lora(pipe, path: str) -> None:
    """pipe.load_lora_weights, with one fix: transformers 5 dropped CLIPTextModel's `text_model` level
    (CLIPTextModelWithProjection, SDXL's second encoder, kept it),
    but diffusers still names text-encoder LoRA layers `text_model.encoder...`, so they matched nothing
    (IndexError in get_peft_kwargs). Renamed here before loading."""
    # unet_config: maps LoRAs in Stability's layout (input_blocks.8.1...) onto diffusers' names, as
    # load_lora_weights does; without it those layers matched nothing (NoMatchingPeftModuleError)
    sd, alphas = pipe.lora_state_dict(path, unet_config=pipe.unet.config)
    for name in ("text_encoder", "text_encoder_2"):    # CLIPTextModel lost it; ...WithProjection kept it
        te = getattr(pipe, name, None)
        if te is not None and not hasattr(te, "text_model"):
            fix = lambda d, n=name: {k.replace(f"{n}.text_model.", f"{n}."): v for k, v in d.items()}
            sd, alphas = fix(sd), alphas and fix(alphas)
    pipe.load_lora_into_unet(sd, alphas, pipe.unet, adapter_name="style", _pipeline=pipe)
    for name in ("text_encoder", "text_encoder_2"):
        te = getattr(pipe, name, None)
        if te is not None and any(k.startswith(name + ".") for k in sd):
            pipe.load_lora_into_text_encoder(sd, alphas, te, prefix=name, adapter_name="style", _pipeline=pipe)


def apply_lora(pipe, job: RenderJob, log) -> None:
    """The job's LoRA in the loaded pipeline, swapped without reloading the model: the old one unloaded,
    the new one loaded once, its strength set every render."""
    cur = getattr(pipe, "_dwarp_lora", "")
    if cur != job.lora:
        if cur:
            pipe.unload_lora_weights()
        if job.lora:
            t = time.time()
            try:
                load_lora(pipe, job.lora)
            except Exception:                   # a half-loaded LoRA would block the next one's name
                pipe.unload_lora_weights()
                pipe._dwarp_lora = ""
                raise
            log(f"LoRA {Path(job.lora).stem} loaded in {time.time() - t:.1f}s")
        pipe._dwarp_lora = job.lora
    if job.lora:
        pipe.set_adapters(["style"], [job.lora_weight])
        log(f"LoRA {Path(job.lora).stem} at {job.lora_weight}")


def load_embeddings(pipe, job: RenderJob, texts, log) -> None:
    """Load the embeddings named in these prompts into the pipeline's text encoder (once per loaded
    pipeline, per strength). A name matches as a whole word: `charcoalstyle-1000`, not
    `charcoalstyle-100` inside it.

    `job.embed_weight` scales the trained vectors on the way in. There is nothing to turn down after
    the fact: an embedding is not a module hanging off the model, it is extra rows in CLIP's
    token-embedding table, and once they are in, the token is a word like any other. So the knob has
    to act here, before the word exists.

    It is NOT a LoRA weight. Every real token in that table has roughly the same length, so a scaled
    embedding is not "more of the style", it is a token shouting -- which is why below 1 reads
    honestly as less, while much above 1 drowns the rest of the prompt instead of strengthening it.
    """
    files = embedding_files(job.embeddings_dir)    # a small folder: rescanned, so new ones show up
    if not files:
        return
    text = "\n".join(t for t in texts if t)
    named = [n for n in files if re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", text)]
    if not named:
        return
    if job.family == "sdxl":
        log(f"embeddings {named} are for SD 1.5 / SD 2.x — ignored with SDXL")
        return
    weight = max(0.0, min(2.0, float(getattr(job, "embed_weight", 1.0) or 0.0)))
    done = pipe.__dict__.setdefault("_dwarp_embeddings", {})
    if any(w != weight for w in done.values()):
        # The strength changed, and scaled rows cannot be rescaled -- the old number is baked into
        # them. Everything goes out (tokens and rows both) and the named ones come back at the new
        # one; the files are a few hundred KB, so this costs nothing worth measuring.
        try:
            pipe.unload_textual_inversion()
            done.clear()
        except Exception as e:
            log(f"embedding strength {weight:.2f} not applied: {str(e).splitlines()[0][:120]}")
    for n in named:
        if n in done:
            continue
        try:
            # Which rows arrived is read off the tokenizer rather than the file: one embedding may be
            # several vectors (diffusers names them `n`, `n_1`, `n_2`...), and this way every file
            # layout diffusers accepts is handled without this knowing one from another.
            first = len(pipe.tokenizer)
            pipe.load_textual_inversion(str(files[n]), token=n)
            added = list(range(first, len(pipe.tokenizer)))
            if weight != 1.0 and added:
                table = pipe.text_encoder.get_input_embeddings().weight   # after the resize, not before
                with torch.no_grad():
                    table[added] *= weight
            done[n] = weight
            log(f"embedding {n} loaded" + (f" at {weight:.2f}" if weight != 1.0 else ""))
        except Exception as e:                  # an SDXL / broken file: say so, keep rendering
            done[n] = weight
            log(f"embedding {n} skipped: {str(e).splitlines()[0][:120]}")


def encode_prompts(pipe, job: RenderJob, device, prompts: list[str], log=lambda m: None) -> list[dict]:
    """Encode each prompt once per job. SDXL's text encoders visit the GPU just for this."""
    load_embeddings(pipe, job, [*prompts, job.negative], log)
    sdxl = job.family == "sdxl"
    if sdxl:
        pipe.text_encoder.to(device)
        pipe.text_encoder_2.to(device)
    out = []
    with torch.inference_mode():
        for p in prompts:
            if sdxl:
                pe, npe, ppe, nppe = pipe.encode_prompt(
                    prompt=p, device=device, num_images_per_prompt=1,
                    do_classifier_free_guidance=job.cfg > 1, negative_prompt=job.negative or None)
                out.append(dict(prompt_embeds=pe, negative_prompt_embeds=npe, pooled_prompt_embeds=ppe,
                                negative_pooled_prompt_embeds=nppe))
            else:
                pe, npe = pipe.encode_prompt(p, device, 1, job.cfg > 1, job.negative or None)
                out.append(dict(prompt_embeds=pe, negative_prompt_embeds=npe))
    if sdxl:
        pipe.text_encoder.to("cpu")
        pipe.text_encoder_2.to("cpu")
        torch.cuda.empty_cache()
    return out


def travel(keys: list, embeds: list[dict], blend: int, f: int) -> tuple[dict, str]:
    """Conditioning at source frame f: the last keyframe at or before f, morphing in from the
    previous one over `blend` frames. Returns the embeds and a short description for the log."""
    j = max([k for k, (kf, _) in enumerate(keys) if kf <= f] or [0])
    if j == 0 or blend <= 0 or f >= keys[j][0] + blend:
        return embeds[j], f"prompt {j + 1}"
    w = (f - keys[j][0]) / blend
    a, b = embeds[j - 1], embeds[j]
    return ({k: None if a[k] is None else torch.lerp(a[k], b[k], w) for k in a},
            f"prompt {j} -> {j + 1} {w:.0%}")


def deck_mix(cache: dict, decks: list, x: float):
    """The two decks, mixed: 0 is all left, 1 is all right. One deck loaded is that deck on its own,
    which is what a record waiting to be cued up should sound like."""
    a = cache.get(decks[0]) if decks else None
    b = cache.get(decks[1]) if len(decks) > 1 else None
    if a is None or b is None:
        return a if a is not None else b
    x = min(1.0, max(0.0, float(x)))
    return [torch.lerp(p, q, x) for p, q in zip(a, b)]


def deck_gain(job, decks: list) -> float:
    """What the adapter is scaled to: each deck's own Strength, mixed by where the fader sits, so
    riding the fader rides the gains with it. A deck with no gain of its own falls back to the
    single style_scale, which is what every render made before the decks existed has."""
    if not decks:
        return float(job.style_scale)
    g = list(job.style_gains or [])
    k = [float(g[n]) if n < len(g) and g[n] is not None else float(job.style_scale)
         for n in range(len(decks))]
    if len(k) < 2:
        return k[0]
    return k[0] + (k[1] - k[0]) * min(1.0, max(0.0, float(job.style_mix)))


# Models survive between jobs: the pipeline for the last (checkpoint, family, ControlNets),
# plus RAFT and the annotators, which never change.
_CACHE: dict = {}


def cached_pipeline(job: RenderJob, device, log):
    key = (job.checkpoint, job.family, tuple(dict.fromkeys(c.path for c in job.controlnets)))   # union: depth / depth+edge share one net
    if _CACHE.get("pipe_key") != key:
        _CACHE.pop("pipe", None)
        torch.cuda.empty_cache()
        t = time.time()
        _CACHE["pipe"] = load_pipeline(job, device)
        _CACHE["pipe_key"] = key
        log(f"loaded {Path(job.checkpoint).name} + {len(key[2])} ControlNet(s) in {time.time() - t:.1f}s")
    else:
        log(f"reusing loaded {Path(job.checkpoint).name}")
    return _CACHE["pipe"]


class DiffDiffusion:
    """Per-pixel img2img strength as a step callback (Differential Diffusion, Levin & Fried 2023).

    `amount` (1x1xHxW, 0..1) is the share of the run's steps each pixel may change in: 1 = all of
    them, 0.5 = only the second half, 0 = none. Until its turn a pixel is held at the init image,
    re-noised to the current step, so it joins the denoise at exactly the right noise level.
    Held pixels also get the init as the model's clean-image prediction (as ComfyUI's masked
    sampling does), so a multistep solver's history stays on the init's path: without that, a
    pixel's first free step reused a stale prediction and trusted areas flickered more.
    The init latents and noise are the pipeline's own (caught as it noises the start latents).
    Use as a context manager around the pipeline call."""

    def __init__(self, pipe, amount: torch.Tensor):
        self.pipe, self.amount_px = pipe, amount
        self.orig = self.noise = self.amount = self.held = None

    def _prepare_latents(self, *a, **k):
        sch = self.pipe.scheduler
        real = sch.add_noise

        def catch(orig, noise, t):
            self.orig, self.noise = orig, noise
            return real(orig, noise, t)
        sch.add_noise = catch
        try:
            return self._orig_prepare(*a, **k)
        finally:
            del sch.add_noise

    def _init_amount(self):
        if self.held is None:                   # first step: everything below amount 1 is held
            self.amount = F.interpolate(self.amount_px.float(), self.orig.shape[-2:], mode="area").to(self.orig)
            self.held = self.was_held = self.amount < 1

    def _convert(self, *a, **k):
        x0 = self._orig_convert(*a, **k)
        self._init_amount()
        hist = getattr(self.pipe.scheduler, "model_outputs", None)
        released = self.was_held & ~self.held
        if hist and hist[-1] is not None and released.any():
            # A plain run's first step is first order; give just-released pixels the same by making
            # their "previous prediction" equal this one (the multistep correction term vanishes).
            hist[-1] = torch.where(released, x0, hist[-1])
        self.was_held = self.held
        return torch.where(self.held, self.orig.to(x0.dtype), x0)

    def __enter__(self):
        sch = self.pipe.scheduler
        self._orig_prepare = self.pipe.prepare_latents
        self.pipe.prepare_latents = self._prepare_latents
        # multistep solvers (DPM++, UniPC) predict x0 through convert_model_output: pin held pixels there
        # too; Euler, DDIM, Heun, LCM have no such step and rely on the per-step holding alone
        self.hooked = hasattr(sch, "convert_model_output")
        if self.hooked:
            self._orig_convert = sch.convert_model_output
            sch.convert_model_output = self._convert
        return self

    def __exit__(self, *exc):
        del self.pipe.prepare_latents           # back to the class methods
        if self.hooked:
            del self.pipe.scheduler.convert_model_output

    def __call__(self, pipe, i, t, kw):
        # After step i the scheduler sits at step i+1; add_noise uses that level (sigma 0 at the end).
        n, k = pipe.num_timesteps, i + 1
        self._init_amount()
        self.held = self.amount < 1 - k / n
        if self.held.any():
            sch = pipe.scheduler
            if getattr(sch, "step_index", None) is None:
                # DDIM / LCM noise to the timestep they're given, not their own step: hand them the next one
                ts = sch.timesteps
                at = (ts == t).nonzero()
                nxt = ts[at[0, 0] + 1] if len(at) and at[0, 0] + 1 < len(ts) else ts[-1]
                t = nxt
            ref = sch.add_noise(self.orig, self.noise, t.reshape(1))
            kw["latents"] = torch.where(self.held, ref, kw["latents"])
        return kw


def control_hint(img: np.ndarray, kind: str, depth_model: str = "midas") -> Image.Image:
    """One control hint for one RGB frame, with the cached annotator -- what the Guidance card
    shows so a pass can be judged before it is rendered. Same annotator the render uses, so the
    preview is the hint and not an impression of it."""
    return _CACHE.setdefault("ann", Annotators(torch.device("cuda")))(kind, img, depth_model)


def depth_map(img: np.ndarray, depth_model: str = "midas") -> Image.Image:
    """The depth hint for one RGB frame (DepthDiff preview)."""
    return control_hint(img, "depth", depth_model)


def free_models():
    _CACHE.clear()
    torch.cuda.empty_cache()


# ------------------------------------------------------------------ the loop
Progress = Callable[[str, int, int, str], None]      # stage, frame, total, message


def render(job: RenderJob, progress: Progress = lambda *a: None, cancelled: Callable[[], bool] = lambda: False,
           log: Callable[[str], None] = print, live: Callable[[], dict | None] = lambda: None,
           on_keys: Callable[[list, int], None] = lambda keys, blend: None) -> list[Path]:
    """`live` is polled before every frame; it returns None, or edits sent while the job runs, for
    the frames still to come: new prompt travel ("prompt_keys": [[frame, prompt], ...], "prompt_blend")
    and/or "now": a prompt that becomes a keyframe at the frame about to render (Live mode), and/or
    "camera": new Text / Image -> Video camera values ({cam_zoom, cam_rotate, ...}), eased in over a few frames.
    `on_keys` hears the keyframes in use at the start and after every edit."""
    if job.family in ("comfy", "h3"):          # rendered on Comfy Cloud, so nothing loads here at all
        from engine.cloud import render_cloud   # ("h3" is what the mode was called before it had workflows)
        return render_cloud(job, progress, cancelled, log)
    fetch_known(job, log, progress)            # first use: models DWARP can download, before anything loads
    if job.motion:                             # Motion: AnimateDiff instead of the frame-by-frame warp
        from engine.animatediff import render_ad
        return render_ad(job, progress, cancelled, log, live, on_keys)
    device = torch.device("cuda")
    out = Path(job.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stack = live_stack = None                  # the layer stack, composited frame by frame if there is one
    # No folders are made here: every save goes through into(), so the run folder ends up holding
    # what the run produced and nothing else.
    (out / "job.json").write_text(json.dumps(asdict(job), indent=2), encoding="utf-8")
    # The settings, to be carried inside every frame this render writes. Built once: a PngInfo is
    # the same object for all of them, and reading meta.json per frame would be a file read a frame
    # for a block that cannot change.
    import stamp                              # repo root; nothing of the engine's, so no cycle
    stamp_png = stamp.png_info(stamp.block(out))

    t0 = time.time()
    # Each net says where it reads from. Older runs said it once for the whole job -- pose_clip, a
    # drawn skeleton for the pose net, and guide_clip read by the kinds in guide_kinds -- so those
    # fold onto the nets here and there is one path through the rest.
    for c in job.controlnets:
        if c.src:
            continue
        if job.pose_clip and c.kind == "openpose":
            c.src, c.drawn, c.loop = job.pose_clip, True, job.pose_loop
        elif job.guide_clip and c.kind in set(job.guide_kinds):
            c.src, c.drawn, c.loop = job.guide_clip, False, job.pose_loop
    steer: dict[str, list[Path]] = {}
    for c in job.controlnets:
        if c.src and c.src not in steer:
            steer[c.src] = guide_frames(job, c.src, out / "guide_src" / str(len(steer)))
            log(f"{c.kind} from {Path(c.src).name}: {len(steer[c.src])} frames"
                + (" (drawn, the detector is not run)" if c.drawn else " (its detector runs on it)"))
    # Live markers. Under Live the Capture panel pushes the picture it is already drawing into the
    # running job, and the net whose kind it names reads THAT instead of this frame or a clip --
    # which is the only way a performance can steer a render that has already started, since a
    # guidance clip is cut to frames before the first one is painted.
    #
    # Kept between frames rather than consumed. Pushes arrive on the camera's clock and frames are
    # painted on the card's, so a frame landing between two pushes holds the last picture instead of
    # falling back to the source for one frame and returning -- which would read as a flinch.
    # A push naming a file that is not there is how the camera says it has gone: that kind drops out
    # and its card goes back to whatever it was reading before, with no restart.
    live_hint: dict[str, tuple[bool, np.ndarray]] = {}
    live_said: set = set()
    shapes, shape_hint = [], None
    if job.shape:
        shapes = shape_frames(job, out / "shape_src")
        # Pull: the mask is a depth hint. With the clip's depth net already on, it joins that hint (the
        # nearer of the two); otherwise it's a net of its own
        if job.shape_pull > 0:
            if any(c.kind == "depth" for c in job.controlnets):
                shape_hint = "merge"
            elif job.shape_cn:
                job.controlnets = [*job.controlnets, ControlSpec("shape", job.shape_cn, job.shape_pull * job.shape_opacity, repo=job.shape_cn_repo)]
                shape_hint = "own"
        if job.shape_illusion > 0 and job.shape_qr_cn:
            if job.family == "sdxl" and any(is_union(c.path) for c in job.controlnets):
                # the Union net can't share a pipeline with a plain one: illusion takes the ControlNet slot
                job.controlnets = [c for c in job.controlnets if not is_union(c.path)]
                shape_hint = None if shape_hint in ("own", "merge") else shape_hint
                log("SDXL: illusion replaces the Union ControlNets (depth / edge / pull) for this render")
            job.controlnets = [*job.controlnets, ControlSpec("qr", job.shape_qr_cn, job.shape_illusion, end=0.85)]   # released for the last steps: details blend it in
        log(f"shape {Path(job.shape).name}: {len(shapes)} frame{'s' * (len(shapes) > 1)}, pull {job.shape_pull}"
            f"{' (joins the depth hint)' if shape_hint == 'merge' else ''}, repaint {job.shape_repaint}, follow {job.shape_follow}, nudge {job.shape_nudge}")
    t2v = job.t2v_frames > 0
    if t2v:                                     # no clip: the frames come from the prompt and the camera
        src_paths = [None] * job.t2v_frames
        total = job.t2v_frames
        log(f"{'image' if job.init_image else 'text'} -> video: {total} frames at {job.width}x{job.height}, {'3D ' if job.cam_3d else ''}camera zoom {job.cam_zoom} rotate "
            f"{job.cam_rotate} pan {job.cam_x}/{job.cam_y}" + (f" turn {job.cam_yaw} tilt {job.cam_pitch}" if job.cam_3d else "")
            + " per frame" + (f", on {job.nth}s" if job.nth > 1 else ""))
        # A stack here has nothing under it on disk: the frame it goes over is the one being
        # painted -- grey at the start, then the previous painting carried on by the camera. So it
        # is composited at the moment that frame exists (`lay` below) rather than extracted into a
        # source of its own, which is also what lets a pulse beat over a thing that does not exist
        # until it is drawn.
        if getattr(job, "layers", None) and layerlib.plan(layerlib.clean(job.layers)):
            progress("extracting", 0, 0, "extracting the layers")
            stack = layerlib.FrameStack(job, out, extract_frames, log, over=True)
    else:
        progress("extracting", 0, 0, "extracting frames")
        # A layer stack is not flattened up front here. Every layer is kept as frames and the one
        # being painted is composited at the moment it is painted, so a slider can still move while
        # the render runs -- the same channel Live camera and Live prompt come down.
        if getattr(job, "layers", None) and layerlib.plan(layerlib.clean(job.layers)):
            progress("extracting", 0, 0, "extracting the layers")
            stack = layerlib.FrameStack(job, out, extract_frames, log)
            src_paths = stack.paths
        else:
            src_paths = extract_frames(job, out / "src")
            # A picture as the source: it is one frame, and the length is the one you asked for.
            # Boil repaints each of them from the same picture with its own noise; Warp has no
            # motion to follow, so the paint builds on itself instead.
            if len(src_paths) == 1 and job.source_frames > 1:
                src_paths = src_paths * job.source_frames
        total = len(src_paths)
        log(f"extracted {total} frames at {job.width}x{job.height} (every {job.nth}) in {time.time() - t0:.1f}s")

    color_ref_t = colour_ref(job, device, log)

    progress("loading", 0, total, "loading models")
    fetch_missing(job, log)
    # Before the weights go on: a card another program has already filled is worth saying so about
    # now, rather than a minute and a half from now with eight gigabytes loaded on top of it.
    vram.check(job.vram_ceiling, "before loading")
    pipe = cached_pipeline(job, device, log)
    apply_lora(pipe, job, log)
    # The decks: an embed per record, encoded up front. The image encoder is 1.2 GB to move onto
    # the card and off again while an encoded picture is a few dozen KB, so the pair goes in one
    # visit. With one picture and no decks this is exactly what it always was.
    sblend = max(0, int(job.style_blend))
    last_scale, last_mix = None, None    # what the adapter is scaled to now; None = not set yet
    decks = [str(q) for q in (job.style_decks or []) if q][:2]
    ip_cache = style_embeds(pipe, job, device, log, pictures=decks) if decks else {}
    # What frame 1 starts on. The base picture when it is in the cache, otherwise whatever is --
    # with the decks the base need not be on either of them, and the per-frame mix takes over
    # immediately anyway; this is only so nothing is ever holding None.
    ip_embeds = (ip_cache.get(job.style_image) or next(iter(ip_cache.values()), None)) if ip_cache \
        else style_embeds(pipe, job, device, log)
    pipe.scheduler = make_scheduler(pipe._dwarp_scheduler_config, job.sampler, job.schedule)
    log(f"sampler {job.sampler}, schedule {job.schedule} ({type(pipe.scheduler).__name__})")
    if total > 1 and not job.fresh and not t2v and "flow" not in _CACHE:
        _CACHE["flow"] = Flow(device)
    flow = _CACHE.get("flow")
    ann = partial(_CACHE.setdefault("ann", Annotators(device)), depth_model=job.depth_model)   # this job's depth model

    keys = sorted([int(f), str(p)] for f, p in job.prompt_keys) or [[0, job.prompt]]
    blend = job.prompt_blend
    # Encoded prompts by text, so a live edit only encodes what's new. SD1.5 without travel keeps
    # passing the text itself until a live edit arrives; everything else goes through embeds.
    encoded: dict[str, dict] = {}

    def embeds_for(ks):
        new = list(dict.fromkeys(p for _, p in ks if p not in encoded))
        if new:
            encoded.update(zip(new, encode_prompts(pipe, job, device, new, log)))
        return [encoded[p] for _, p in ks]

    load_embeddings(pipe, job, [p for _, p in keys] + [job.prompt, job.negative], log)   # the plain-text path too
    embeds = embeds_for(keys) if job.family == "sdxl" or len(keys) > 1 else None
    if len(keys) > 1:
        log(f"prompt travel: {len(keys)} keyframes at source frames {[f for f, _ in keys]}, blend {blend}")
    edits = []                                  # live prompt edits, kept in job.json next to the start state
    cam_target = {k: getattr(job, k) for k in CAM_KEYS}   # Live camera: where each value is heading
    on_keys(keys, blend)
    last_cond = None
    union = type(getattr(pipe, "controlnet", None)).__name__ == "ControlNetUnionModel"
    written, prev_src, prev_out, first_out, prev_smask = [], None, None, None, None
    # Denoise can climb across the clip (job.style_end): the model keeps more of the source at
    # the start and invents more by the end. Frame Lock is a share of Denoise, so it rides the
    # same ratio rather than staying pinned to where it was at frame 0.
    lock_ratio = ((1 - job.frame_lock) if 0 <= job.frame_lock <= 1
                  else (job.style_next / job.style) if job.style_next >= 0 and job.style > 0 else None)

    def denoise_at(n: int, count: int) -> float:
        if job.style_end < 0 or count < 2:
            return job.style
        t = n / (count - 1)
        k = job.style_shape if job.style_shape and job.style_shape > 0 else 1.0
        if k != 1.0:
            t = t ** k
        return round(job.style + (job.style_end - job.style) * t, 4)

    style_now = job.style
    style_next = job.style_next if job.style_next >= 0 else round(job.style * 0.65, 3)
    # Text / Image -> Video: later frames repaint the moved previous frame at Frame Lock's strength when one is
    # given (a high Denoise every frame compounds: colour and contrast cook); -1 = Denoise throughout
    t2v_next = job.style_next if job.style_next >= 0 else job.style
    if t2v:
        log(f"frame 1 from {'the image ' + Path(job.init_image).name if job.init_image else 'the prompt'}, then denoise {t2v_next} on the moved previous frame; colour match {job.color_match}")
    elif job.fresh:
        log(f"boil: every frame repainted from its source (no warp), denoise {job.style}; colour match {job.color_match}")
    else:
        log(f"denoise {job.style} on frame 0, {style_next} after{' (untrusted pixels: full style)' if job.diff else ''}; "
            f"colour match {job.color_match}")
    for i, sp in enumerate(src_paths):
        # t2v composites later, over the frame it has painted; so does an overlay stack that began
        # mid-render -- it has no base of its own, and writing it over src/ would put the drawing on
        # black in place of the frame.
        if stack and not t2v and not stack.over:
            stack.write(i, live_stack)          # the stack as it stands, not as it was at the start
        if job.style_end >= 0:                  # a ramp: this frame's Denoise, and its Frame Lock
            style_now = denoise_at(i, len(src_paths) or 1)
            style_next = (round(style_now * lock_ratio, 4) if lock_ratio is not None
                          else round(style_now * 0.65, 3))
            t2v_next = style_next if job.style_next >= 0 else style_now
        else:
            style_now = job.style
        if cancelled():
            log("cancelled")
            break
        # Between frames is where the card is fullest and where stopping is cheapest: everything up
        # to here is already written to disk, so the run survives the stop with the frames it got.
        vram.check(job.vram_ceiling, f"at frame {i + 1}")
        upd = live()
        # The three dials the loop already reads per frame, or nearly: Denoise, Frame Lock and
        # Source mix. style_next is worked out once before the loop, so it is worked out again here.
        if upd and any(k in upd for k in ("style", "style_next", "style_end", "style_shape", "flow_blend")):
            for k in ("style", "style_next", "style_end", "style_shape", "flow_blend"):
                if k in upd:
                    setattr(job, k, float(upd[k]))
            style_next = job.style_next if job.style_next >= 0 else round(job.style * 0.65, 3)
            t2v_next = job.style_next if job.style_next >= 0 else job.style
            lock_ratio = (job.style_next / job.style) if job.style_next >= 0 and job.style > 0 else None
            edits.append({"from_frame": i, **{k: getattr(job, k)
                                              for k in ("style", "style_next", "style_end", "style_shape", "flow_blend")
                                              if k in upd}})
            (out / "job.json").write_text(json.dumps(asdict(job) | {"live_edits": edits}, indent=2), encoding="utf-8")
            log(f"live from frame {i + 1}: denoise {job.style}, next {style_next}, "
                f"source mix {1 - job.flow_blend:.2f}")
        # The markers, if Live is pushing them. Filled, not fitted, exactly as a guidance clip is:
        # a 16:9 performance steering a 1:1 render is centre-cropped the way the camera view's own
        # box draws it, so what you saw yourself inside is what the net is handed.
        if upd and isinstance(upd.get("live_hints"), dict):
            for kind, h in (upd["live_hints"] or {}).items():
                path = str((h or {}).get("path") or "")
                if not os.path.isfile(path):
                    live_hint.pop(kind, None)
                    continue
                try:
                    pic = Image.open(path).convert("RGB")
                except Exception:
                    continue                    # half a file, or none: the last one stands
                pic = ImageOps.fit(pic, (job.width, job.height), Image.LANCZOS)
                live_hint[kind] = (bool((h or {}).get("drawn")), np.asarray(pic))
            if set(live_hint) != live_said:     # said when it changes, not thirty times a second
                live_said = set(live_hint)
                log(f"live markers from frame {i + 1}: "
                    + (", ".join(sorted(live_said)) if live_said else "none, back to the source"))
        # Another picture for the style ref, mid-render. Only the embeds are made again: this job's
        # IP-Adapter is already in the UNet and the picture is all that changed, so style_embeds
        # skips its load branch and this is the image encoder visiting the GPU for one 224 px
        # picture and going back -- a second or so, here between frames where the card is emptiest.
        # A render that started WITHOUT a style ref is left alone: it has no adapter loaded and no
        # adapter named, and putting one in mid-run is not a between-frames job.
        # Live Strength / style only. The scale is a setting on the pipeline rather than anything
        # baked into an embed, so this costs nothing at all: no encode, no visit to the encoder,
        # the next frame simply has it. It stands apart from the picture's block below because that
        # one steps aside whenever cues come with the edit -- which is every push once there are
        # cues, and a slider that moves nothing is worse than no slider.
        if upd and any(k in upd for k in ("style_scale", "style_only", "style_gains")) and job.ip_adapter:
            was = (job.style_scale, job.style_only, list(job.style_gains or []))
            if "style_scale" in upd:
                job.style_scale = float(upd["style_scale"])
            if "style_only" in upd:
                job.style_only = bool(upd["style_only"])
            if isinstance(upd.get("style_gains"), list):
                job.style_gains = [float(g) for g in upd["style_gains"][:2]]
            # Every push carries all three: only a move is worth a line. The scale itself is set
            # down in the loop, which is the one place that knows where the fader is.
            if (job.style_scale, job.style_only, list(job.style_gains or [])) != was:
                edits.append({"from_frame": i, "style_scale": job.style_scale,
                              "style_only": job.style_only, "style_gains": list(job.style_gains or [])})
                (out / "job.json").write_text(json.dumps(asdict(job) | {"live_edits": edits}, indent=2), encoding="utf-8")
                log(f"live style ref from frame {i + 1}: strength "
                    + (" / ".join(f"{g:.2f}" for g in job.style_gains) if job.style_gains else f"{job.style_scale:.2f}")
                    + (" (style only)" if job.style_only else " (style + content)"))
        if upd and "style_image" in upd and not ip_cache and job.ip_adapter:
            before = job.style_image
            job.style_image = str(upd["style_image"])
            try:
                ip_embeds = style_embeds(pipe, job, device, log)
            except Exception as e:              # a picture that vanished, a decode that failed:
                job.style_image = before        # carry on with the one that was working
                log(f"live style ref from frame {i + 1}: ignored — {e}")
            else:
                edits.append({"from_frame": i, "style_image": job.style_image})
                (out / "job.json").write_text(json.dumps(asdict(job) | {"live_edits": edits}, indent=2), encoding="utf-8")
                log(f"live style ref from frame {i + 1}: {Path(job.style_image).name} at {job.style_scale}")
        # Live decks: a picture cued onto one of them, or the fader moved. The fader itself is
        # free -- both records are already encoded -- so riding it costs a lerp a frame and nothing
        # else; only a picture new to the pair visits the encoder. Every move is written down with
        # the frame it happened on, so the performance is in job.json and can be read back.
        if upd and any(k in upd for k in ("style_decks", "style_mix", "style_mix_to", "style_blend")) \
                and job.ip_adapter and job.style_image:
            fresh = [str(q) for q in (upd.get("style_decks") if "style_decks" in upd else decks) if q][:2]
            try:
                new = [q for q in dict.fromkeys(fresh) if q not in ip_cache]
                if new:                         # both at once is one trip for the encoder, not two
                    ip_cache |= style_embeds(pipe, job, device, log, pictures=new)
            except Exception as e:              # a record that is not there: keep the pair that plays
                log(f"live decks from frame {i + 1}: ignored — {e}")
            else:
                moved = fresh != decks
                decks, job.style_decks = fresh, fresh
                # The pair on the decks is never let go, and the two records before them are kept
                # as well: a record coming back is an encoder trip saved, and four of them is five
                # megabytes. Anything older goes -- every record that had ever been on a deck used
                # to stay encoded for the rest of the render, which is what made the gauge climb.
                spare = [q for q in ip_cache if q not in fresh]
                for q in spare[:max(0, len(spare) - 2)]:
                    del ip_cache[q]
                if moved:
                    torch.cuda.empty_cache()
                if "style_mix" in upd:                  # a hand on the fader: it is now in charge
                    job.style_mix, job.style_mix_to = min(1.0, max(0.0, float(upd["style_mix"]))), -1.0
                if "style_mix_to" in upd:                # the button: somewhere to head for
                    job.style_mix_to = min(1.0, max(-1.0, float(upd["style_mix_to"])))
                if "style_blend" in upd:                 # how long the next press takes
                    sblend = job.style_blend = max(0, int(upd["style_blend"]))
                edits.append({"from_frame": i, "style_decks": fresh, "style_mix": job.style_mix})
                (out / "job.json").write_text(json.dumps(asdict(job) | {"live_edits": edits}, indent=2), encoding="utf-8")
                # A fader ride is a hundred little edits; the log wants the moves, not the tremor.
                if moved or last_mix is None or abs(job.style_mix - last_mix) >= 0.05 or "style_mix_to" in upd:
                    last_mix = job.style_mix
                    log(f"live decks from frame {i + 1}: " + " / ".join(Path(q).name for q in fresh)
                        + (f" crossfading to {job.style_mix_to:.0%} over {sblend} frames"
                           if job.style_mix_to >= 0 else f" at {job.style_mix:.2f}"))
        if upd and upd.get("layers") is not None:
            live_stack = layerlib.clean(upd.pop("layers"))
            # Nothing was stacked when this started, and now something is. A generated layer --
            # noise, a solid -- is drawn as it is composited, so there is nothing to wait for; a
            # STILL is one resize, which is a live edit too, and it is how a stroke made mid-render
            # reaches the frames still to come, a drawing being two pictures. A clip is not: pulling
            # its frames at this render's size means stopping the render to decode one.
            #
            # It goes on as an OVERLAY -- over=True, no base -- because the bottom of this render
            # was never missing: in Text -> Video it is the frame being painted, and over a clip (or
            # a flattened stack carried by the camera) it is the frame just loaded. Both are handed
            # to the stack as `under` below.
            if stack is None and live_stack and layerlib.pair_index(live_stack) \
                    and all(L["noise"] or layerlib.still(L) for L in live_stack):
                try:
                    stack = layerlib.FrameStack(job, out, extract_frames, log, over=True,
                                                layers=live_stack)
                except Exception as err:       # a live edit must never be able to end a render
                    log(f"live layers from frame {i + 1}: could not be brought in ({err})")
                    stack = None
            if stack is None:
                live_stack = None
                log(f"live layers from frame {i + 1}: ignored — nothing was stacked when this "
                    f"render started, and a layer with a CLIP behind it cannot be brought in now "
                    f"(a still or a generated layer can)")
                upd.pop("layers", None)
            else:
                edits.append({"from_frame": i, "layers": live_stack})
                (out / "job.json").write_text(json.dumps(asdict(job) | {"live_edits": edits}, indent=2), encoding="utf-8")
                drawn = layerlib.plan(live_stack)
                # No base among them in Text -> Video, nor in a stack that joined mid-render: there
                # the first row is a layer like the rest, and dropping it logged an empty line.
                over = t2v or getattr(stack, "over", False)
                log(f"live layers from frame {i + 1}: "
                    + ", ".join(f"{L['mode']} {L['opacity'] * 100:.0f}%" for L, _ in (drawn if over else drawn[1:])))
        if upd and upd.get("camera"):             # Live camera: new targets; the 3D switch flips at once
            cam = {k: v for k, v in upd.pop("camera").items() if k in CAM_KEYS}
            cam_target.update(cam)
            if "cam_3d" in cam:
                job.cam_3d = bool(cam["cam_3d"])
            edits.append({"from_frame": i, "camera": cam})
            (out / "job.json").write_text(json.dumps(asdict(job) | {"live_edits": edits}, indent=2), encoding="utf-8")
            log(f"live camera from frame {i + 1}: " + ", ".join(f"{k[4:]} {v}" for k, v in cam.items()))
        for k in CAM_KEYS[:-1]:                 # ease: a share of the way each frame, so moves don't jerk
            setattr(job, k, getattr(job, k) + (float(cam_target[k]) - getattr(job, k)) * CAM_EASE)
        if upd and any(k in upd for k in ("prompt_keys", "prompt_blend", "now")):
            keys = sorted([int(f), str(p)] for f, p in upd.get("prompt_keys") or []) or keys
            blend = int(upd.get("prompt_blend", blend))
            if upd.get("now"):                  # Live: from this frame on, morph into the new prompt
                sf = (job.frame_start + i) * max(1, job.nth)
                keys = sorted([k for k in keys if k[0] != sf] + [[sf, str(upd["now"])]])
            te = time.time()
            embeds = embeds_for(keys)
            edits.append({"from_frame": i, "prompt_keys": keys, "prompt_blend": blend})
            (out / "job.json").write_text(json.dumps(asdict(job) | {"live_edits": edits}, indent=2), encoding="utf-8")
            log(f"live prompts from frame {i + 1}: {len(keys)} keyframe{'s' * (len(keys) > 1)} at source frames "
                f"{[f for f, _ in keys]}, blend {blend} ({time.time() - te:.1f}s)")
            on_keys(keys, blend)
            last_cond = None
        tf = time.time()
        smask = None
        if shapes:                              # this frame's Shape mask, 1x1xHxW 0..1 (white = the subject)
            nth = max(1, job.nth)
            last = len(shapes) - 1 if job.shape_end < 0 else min(len(shapes) - 1, job.shape_end // nth)
            first = min(job.shape_start // nth, last)
            k = first + i % (last - first + 1) if job.shape_loop else min(first + i, last)   # loop: In..Out again
            sm = fit_image(Image.open(shapes[k]).convert("L"), job.width, job.height, job.shape_fit)
            smask = torch.from_numpy(np.asarray(sm, dtype=np.float32) / 255).to(device)[None, None]
            b, wp = job.shape_black / 255, job.shape_white / 255      # levels: footage -> a crisp mask
            if b > 0 or wp < 1 or job.shape_mid != 0.5:
                smask = ((smask - b) / max(wp - b, 1e-3)).clamp(0, 1)
                mid = min(max(job.shape_mid, 0.01), 0.99)
                smask = smask.pow(math.log(0.5) / math.log(mid))      # the midtone point maps to 50% grey
            if job.shape_invert:
                smask = 1 - smask
            smask = gaussian_blur(smask, int(job.shape_blur))
            shint = smask                       # the depth pull's hint: the shape itself (its weight fades instead)
            if job.shape_opacity < 1:
                smask = 1 - job.shape_opacity * (1 - smask)
        if t2v:                                 # the "source" is where this frame starts: blank, then the camera
            if prev_out is None and job.init_image:     # Image -> Video: the picture, at render size
                pic = Image.open(job.init_image).convert("RGB").resize((job.width, job.height), Image.LANCZOS)
                src = to_tensor(np.asarray(pic), device)
            elif prev_out is None:
                src = torch.full((1, 3, job.height, job.width), 0.5, device=device)
                if smask is not None and job.shape_nudge > 0:
                    # black outside: what the latent mask holds there. Neutral grey inside: a black start
                    # leaks into step 1 (SD 2.1 then paints the shape black too); grey is near zero in latent
                    pk = smask.max().clamp(min=1e-3)    # a tiny blurred dot never reaches white: relative to its peak
                    core = ((smask / pk - 0.8) / 0.2).clamp(0, 1)   # the soft edge starts black too: no grey halo
                    src = src * torch.lerp(torch.ones_like(smask), core, job.shape_nudge)
            elif job.cam_3d:                    # the previous frame's own depth carries it into space
                prev_np = (prev_out[0].permute(1, 2, 0).cpu().numpy() * 255).astype(np.uint8)
                dmap = ann("depth", prev_np).convert("L")
                dmap.save(into(out / "control" / "depth" / f"{i:06d}.jpg"), quality=90)
                disp = torch.from_numpy(np.asarray(dmap, dtype=np.float32) / 255).to(device)[None, None]
                src = camera_move_3d(prev_out, gaussian_blur(disp, 2), job)   # soft steps, fewer tears
            else:
                src = camera_move(prev_out, job)
            if prev_out is not None and prev_smask is not None and job.shape_follow > 0:   # it travels with the shape
                src = shape_follow(src, prev_smask, smask, job.shape_follow)
            src_np = (src[0].permute(1, 2, 0).cpu().numpy() * 255).astype(np.uint8)
            if stack:
                # The stack lands on the frame rather than being dragged along by the camera: a
                # pulse hits where it is drawn, every frame, and the paint is the thing that travels.
                src_np = stack.lay(i, src_np, live_stack)
                src = to_tensor(src_np, device)
            Image.fromarray(src_np).save(into(out / "src" / f"{i:06d}.jpg"), quality=90)   # the viewer's Source layer
        else:
            src_np = load_rgb(sp)
            # An overlay stack that joined a render already going: the frame just loaded is what it
            # goes over. (One that was there from the start is already in src/, written above.)
            if stack and stack.over:
                src_np = stack.lay(i, src_np, live_stack)
                Image.fromarray(src_np).save(into(out / "src" / f"{i:06d}.jpg"), quality=90)
            src = to_tensor(src_np, device)

        amount = None                           # per-pixel strength, as a share of `strength`
        trust = False                           # job.diff: untrusted pixels get full style
        if prev_out is None or job.fresh or t2v:   # fresh / t2v: every frame starts from its own start
            init = src
        elif job.camera:
            # A still has no motion to follow, so what carries the paint forward is the camera: the
            # previous painted frame moved through space, with this frame's source -- the stack,
            # re-composited -- mixed back into it at Source mix. The overlays therefore land on the
            # screen each frame rather than being dragged along by the move, which is what you want
            # from a pulse over a picture; the paint is the thing that travels.
            if job.cam_3d:
                prev_np = (prev_out[0].permute(1, 2, 0).cpu().numpy() * 255).astype(np.uint8)
                dmap = ann("depth", prev_np).convert("L")
                dmap.save(into(out / "control" / "depth" / f"{i:06d}.jpg"), quality=90)
                disp = torch.from_numpy(np.asarray(dmap, dtype=np.float32) / 255).to(device)[None, None]
                moved = camera_move_3d(prev_out, gaussian_blur(disp, 2), job)   # soft steps, fewer tears
            else:
                moved = camera_move(prev_out, job)
            init = torch.lerp(src, moved, job.flow_blend)
            if DEBUG and i % 10 == 1:           # what the camera actually handed the model, now and then
                to_image(init).save(into(out / "debug" / f"init_{i:06d}.png"))
        else:
            fb = flow(src, prev_src)            # current -> previous
            ff = flow(prev_src, src)            # previous -> current
            warped = warp(prev_out, fb)
            mask = soften_mask(consistency(fb, ff), job.mask_dilate, job.mask_blur)
            init = torch.lerp(src, warped, mask * job.flow_blend)
            # Uncovered pixels (things moving away, new content) have no paint to carry: they start from the
            # raw source, and at a low Next frames the footage shows through and stays. They get the full
            # Denoise, the rest style_next. Only when there is some: those frames cost the full step count.
            if job.diff and style_next < job.style and (mask < 0.5).float().mean() > 0.001:
                trust = True
                amount = torch.lerp(torch.ones_like(mask), torch.full_like(mask, style_next / job.style), mask)
            if DEBUG and i % 10 == 1:           # a few debug snapshots, not every frame
                to_image(mask.expand(-1, 3, -1, -1)).save(into(out / "debug" / f"mask_{i:06d}.png"))
                to_image(init).save(into(out / "debug" / f"init_{i:06d}.png"))

        if smask is not None:
            if job.shape_nudge > 0:             # a bright subject on dark: the start already has the layout
                init = init * (1 - job.shape_nudge * (1 - smask))
        blank = t2v and i == 0 and not job.init_image     # t2v frame 1: from the prompt alone (grey start)
        def shape_img(k):                       # the depth pull reads the mask as is; illusion as 20-80% greys:
            m = shint if k == "shape" else 0.2 + 0.6 * shint   # pure white / black turn into flat areas, greys let
            return Image.fromarray((m[0, 0].cpu().numpy() * 255).astype(np.uint8)).convert("RGB")   # the scene form
        read: dict[str, np.ndarray] = {}           # two nets on one clip read it once
        def steer_np(c):
            """This frame of a net's own steering clip. Held on its last frame once it runs out,
            unless it loops -- a performance that snapped back to its start mid-shot would be a cut
            nobody asked for."""
            if c.src not in read:
                frames = steer[c.src]
                k = i % len(frames) if c.loop else min(i, len(frames) - 1)
                read[c.src] = load_rgb(frames[k])
            return read[c.src]
        def hint_for(c):
            if c.kind in ("shape", "qr"):
                return shape_img(c.kind)
            got = live_hint.get(c.kind)
            if got is not None:                 # Live markers outrank the card's own source
                drawn, npy = got
                return Image.fromarray(npy) if drawn else ann(c.kind, npy)
            if c.src:
                npy = steer_np(c)
                return Image.fromarray(npy) if c.drawn else ann(c.kind, npy)
            return ann(c.kind, src_np)
        hints = [hint_for(c) for c in job.controlnets]
        if shape_hint == "merge":
            hints = [Image.fromarray(np.maximum(np.asarray(h), (shint[0, 0].cpu().numpy() * 255 * job.shape_pull * job.shape_opacity).astype(np.uint8)[..., None]))
                     if c.kind == "depth" else h for c, h in zip(job.controlnets, hints)]
        if smask is not None:
            to_image(smask.expand(-1, 3, -1, -1)).save(into(out / "control" / "shape" / f"{i:06d}.jpg"), quality=90)
        for c, h in zip(job.controlnets, hints):
            h.convert("RGB").save(into(out / "control" / c.kind / f"{i:06d}.jpg"), quality=90)
        if job.diff_source != "off":
            if job.diff_source == "depth":      # reuse the depth ControlNet's map when there is one
                # ... unless that map is the guidance clip's. DepthDiff is a per-pixel share of the
                # strength on THIS frame, so a depth read off another clip would hold the wrong
                # pixels: it gets its own, off the frame being painted.
                depth = next((h for c, h in zip(job.controlnets, hints)
                              if c.kind == "depth" and not c.src), None)
                base = to_tensor(np.asarray((depth or ann("depth", src_np)).convert("RGB")), device)
            else:
                base = src
            dm = diff_mask(base, job)
            to_image(dm.expand(-1, 3, -1, -1)).save(into(out / "control" / "diff" / f"{i:06d}.jpg"), quality=90)
            amount = dm if amount is None else amount * dm
        grow = None                             # Repaint / Follow: per-pixel strength, the run's own set below
        if smask is not None and (job.shape_repaint > 0 or job.shape_follow > 0) and not blank:   # a blank start has nothing to hold
            # Repaint: white at the frame's strength, black holds; where the mask newly spreads (a wipe's edge,
            # a shape growing) gets near-full repaint so what's revealed is drawn fresh.
            # Follow: the inside also gets enough to re-form at the shape's new size
            ring = (smask - prev_smask).clamp(0, 1) if prev_smask is not None else torch.zeros_like(smask)
            ring = gaussian_blur((ring * 4).clamp(0, 1), 6)
            base_s = style_now if i == 0 or job.fresh else t2v_next if t2v else style_next
            top = max(base_s, 0.5 + 0.5 * max(job.shape_repaint, job.shape_follow))
            if job.shape_nudge > 0:             # Text mode: what the mask grows into was black, and a black start
                # leaks through (new growth came out dim, then stayed dim): start it neutral grey instead
                init = torch.lerp(init, torch.full_like(init, 0.5), (ring * job.shape_nudge).expand_as(init))
            inside = base_s + (max(base_s, 0.8) - base_s) * job.shape_follow
            per = torch.lerp(torch.full_like(smask, base_s * (1 - job.shape_repaint)), torch.full_like(smask, inside), smask)
            per = torch.maximum(per, ring * top)
            grow = float(per.max())
            keep = per / grow
            amount = keep if amount is None else amount * keep
        prev_smask = smask
        if smask is not None and job.shape_nudge > 0 and (blank or (t2v and i == 0 and job.init_image)):
            # frame 1 with the mask in the latent: inside generates (Text: from noise; Image: the picture at
            # Denoise), outside stays held at black (full Nudge: all of it; less lets some of it generate too)
            amount = torch.lerp(torch.ones_like(smask), smask, job.shape_nudge)
        if amount is not None and amount.min() >= 1:
            amount = None
        g = torch.Generator(device="cpu").manual_seed(int(job.seed) + i)
        if embeds is None:
            text = dict(prompt=job.prompt, negative_prompt=job.negative or None)
        else:
            text, cond = travel(keys, embeds, blend, (job.frame_start + i) * max(1, job.nth))
            if len(keys) > 1 and cond != last_cond and not cond.endswith("%"):
                log(f"frame {i + 1}: {cond}")
            last_cond = cond
        if decks:
            # The button, rather than the fader: ease across over Blend frames and stop there. A
            # hand on the fader sends a position, which clears this and takes over mid-slide.
            if job.style_mix_to >= 0:
                step = 1.0 / max(1, sblend)
                job.style_mix = (min(job.style_mix + step, job.style_mix_to) if job.style_mix_to > job.style_mix
                                 else max(job.style_mix - step, job.style_mix_to))
                if abs(job.style_mix - job.style_mix_to) < 1e-6:
                    job.style_mix, job.style_mix_to = job.style_mix_to, -1.0
                    log(f"frame {i + 1}: crossfade done, on the {'right' if job.style_mix > 0.5 else 'left'} deck")
            ip_embeds = deck_mix(ip_cache, decks, job.style_mix) or ip_embeds
        # The one place the adapter's scale is set, so the deck gains and the single Strength cannot
        # fight over it: a value, compared, and only set when it has actually moved. Pipe-level and
        # free -- style_only is a per-layer scale under InstantStyle, not a different encode.
        if job.ip_adapter and (decks or job.style_image):
            want = (deck_gain(job, decks), job.style_only)
            if want != last_scale:
                lay = STYLE_LAYERS.get(job.family) if want[1] else None
                pipe.set_ip_adapter_scale(_scaled(lay, want[0]) if lay else want[0])
                last_scale = want
        # The first frame, and only it, may be left alone. A ramp that starts at 0 is a transition
        # that opens on the picture you loaded, and one step of denoise is enough to make it not
        # quite that picture. Later frames always get their step: under a camera a frame nothing
        # repaints is a frame resampled once more, and a run of those is a radial blur, not a still.
        floor = 1.001 / job.steps
        skip = i == 0 and not blank and grow is None and style_now < floor
        strength = (1.0 if blank else   # Nudge: the shape shows through
                    max(grow, floor) if grow is not None else
                    # at least one step: diffusers refuses strength * steps < 1 (Denoise near 0 = the source back)
                    max(style_now if i == 0 or trust or job.fresh else t2v_next if t2v else style_next, floor))
        strength = min(strength, 1.0)       # float32 maths (a mask's peak) can land at 1.0000001: diffusers refuses > 1
        # ControlNet start/end are fractions of the run's steps. A differential run is longer (full
        # style), so rescale them to switch at the same noise levels the trusted pixels saw before.
        share = style_next / job.style if trust else 1.0
        cn = job.controlnets
        starts = [c.start if c.start == 0 else 1 - share + c.start * share for c in cn]
        ends = [1 - share + c.end * share for c in cn]

        def denoise(init_t, hint_imgs, amt, gen):
            """One img2img pass over init_t (a whole frame or a tile) -> 1x3xHxW tensor."""
            kw = dict(**text, image=to_image(init_t), strength=strength, num_inference_steps=job.steps,
                      guidance_scale=job.cfg, generator=gen)
            if ip_embeds is not None:
                kw["ip_adapter_image_embeds"] = ip_embeds
            if init_t.shape[2:] != (job.height, job.width):
                kw.update(height=init_t.shape[2], width=init_t.shape[3])
            dd = DiffDiffusion(pipe, amt) if amt is not None else contextlib.nullcontext()
            if amt is not None:
                kw.update(callback_on_step_end=dd, callback_on_step_end_tensor_inputs=["latents"])
            if union:
                # one network, every hint at once, each tagged with its condition type
                kw.update(control_image=hint_imgs, control_mode=[UNION_MODE[c.kind] for c in cn],
                          controlnet_conditioning_scale=[c.weight for c in cn],
                          control_guidance_start=starts, control_guidance_end=ends)
            elif cn:
                single = len(cn) == 1
                kw.update(control_image=hint_imgs[0] if single else hint_imgs,
                          controlnet_conditioning_scale=cn[0].weight if single else [c.weight for c in cn],
                          control_guidance_start=starts[0] if single else starts,
                          control_guidance_end=ends[0] if single else ends)
            with dd:
                return to_tensor(np.asarray(pipe(**kw).images[0]), device)

        H, W = init.shape[2:]
        if skip:
            res = init                          # frame 1 at a Denoise of nothing: the source, as it is
            log("frame 1 left as it is: denoise under one step")
        elif job.tile and max(H, W) > job.tile:
            # Tiled: each tile denoised on its own at a size SD knows, blended back with feathered seams.
            # Every tile starts from the same init, so the warp's coherence carries through each one.
            acc, wsum = torch.zeros_like(init), torch.zeros_like(init[:, :1])
            th, tw = min(job.tile, H), min(job.tile, W)
            ys, xs = tile_spans(H, th, job.tile_overlap), tile_spans(W, tw, job.tile_overlap)
            for ti, (y, x) in enumerate((y, x) for y in ys for x in xs):
                sl = (slice(None), slice(None), slice(y, y + th), slice(x, x + tw))
                crops = [h.crop((x, y, x + tw, y + th)) for h in hints]
                gt = torch.Generator(device="cpu").manual_seed(int(job.seed) + i + 7919 * ti)
                t_out = denoise(init[sl], crops, None if amount is None else amount[sl], gt)
                wt = tile_weight(th, tw, y, x, H, W, job.tile_overlap, device)
                acc[sl] += t_out * wt
                wsum[sl] += wt
                del t_out, crops
                torch.cuda.empty_cache()        # each tile's scratch back before the next: full SDXL + CN is ~11 GB
            res = acc / wsum.clamp(min=1e-6)
            if i == 0:
                log(f"tiled: {len(ys) * len(xs)} tiles of {tw}x{th}, overlap {job.tile_overlap}")
        else:
            p = int(round(max(H, W) * job.edge_pad / 8)) * 8 if job.edge_pad > 0 else 0
            p = min(p, (min(H, W) - 1) // 8 * 8)        # reflect padding must stay inside the frame
            if p:
                # Edge padding: a mirrored margin repainted with the frame, then cropped off
                def mirror(h):
                    a = np.asarray(h)
                    return Image.fromarray(np.pad(a, ((p, p), (p, p)) + ((0, 0),) * (a.ndim - 2), mode="reflect"))
                res = denoise(F.pad(init, (p, p, p, p), mode="reflect"), [mirror(h) for h in hints],
                              None if amount is None else F.pad(amount, (p, p, p, p), mode="replicate"),
                              g)[:, :, p:p + H, p:p + W]
                if i == 0:
                    log(f"edge padding: {p}px mirrored on each side, cropped after")
            else:
                res = denoise(init, hints, amount, g)
        cm_mask = smask if job.shape_nudge > 0 else None   # outside black: judge colour by the shape only;
        # a background (on / Video mode) is part of the picture and drifts too: the whole frame, as without a mask
        if color_ref_t is not None:
            # A picture to aim at: every frame goes to it, the first one included. There is nothing
            # to establish and nothing that can drift -- the target is the same on frame 300 as on
            # frame 1, which is the whole point of handing it a picture rather than a frame.
            res = match_color(res, color_ref_t, job.color_match, cm_mask, None)
        elif first_out is None and (cm_mask is None or cm_mask.mean() >= 0.05):
            # the colour reference; with a Shape, the first frame where it's big enough to measure (a tiny
            # dot's stats would pull every later frame toward it: a growing shape went dimmer and dimmer)
            first_out, first_smask = res, cm_mask
        elif first_out is not None:
            res = match_color(res, first_out, job.color_match, cm_mask, first_smask)
        path = into(out / "frames" / f"{i:06d}.png")
        # written aside, then renamed: the viewer lists frames/*.png and must never get a half-written one
        to_image(res).save(path.with_suffix(".tmp"), format="PNG", pnginfo=stamp_png)
        os.replace(path.with_suffix(".tmp"), path)
        written.append(path)
        prev_src, prev_out = src, res
        # Hand this frame's scratch memory back every frame. Without it the caching allocator's
        # footprint crept up until the Windows driver spilled into system RAM (30 s -> 235 s/frame).
        del init, hints
        torch.cuda.empty_cache()
        log(f"frame {i + 1}/{total}: {time.time() - tf:.1f}s")
        progress("rendering", i + 1, total, f"frame {i + 1}/{total}")

    return written


def _restore_sound(out: Path, target: Path, log=lambda s: None) -> None:
    """Put the clip's own audio back on the finished mp4.

    The frames are PNGs and carry no sound, but the clip they came from usually does, and a run
    lines up with it exactly: frame n is source frame (frame_start + n) * nth, and the mp4 is timed
    to play at the clip's own rate. So the audio that belongs to this run is that span of the
    original, cut to the length of what was rendered -- stop a render half way and you get half the
    sound, which is the half you have pictures for.

    Silent source, a still, text-to-video, Refine over a folder of frames: nothing to take, and the
    marker is cleared so the run does not claim a soundtrack it has not got.
    """
    import runs as rr                    # the registry owns the probe: it must not cost a torch import

    mark = out / "sound.json"
    try:
        job = json.loads((out / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        job = {}
    src = Path(str(job.get("video") or ""))
    ok = (src.is_file() and not job.get("t2v_frames")
          and src.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".bmp")
          and rr.has_audio(src))
    if not ok:
        mark.unlink(missing_ok=True)
        return
    rate = rr.probe_field(src, "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate") or "0/0"
    try:
        num, _, den = rate.partition("/")
        src_fps = float(num) / float(den or 1)
        secs = float(rr.probe_field(target, "-show_entries", "format=duration"))
    except (TypeError, ValueError, ZeroDivisionError):
        mark.unlink(missing_ok=True)
        return
    if src_fps <= 0 or secs <= 0:
        mark.unlink(missing_ok=True)
        return
    start = max(0.0, int(job.get("frame_start", 0)) * max(1, int(job.get("nth", 1))) / src_fps)
    tmp = target.with_suffix(".snd.mp4")
    try:
        # The picture is already encoded: it is copied, not touched. No -shortest -- audio that runs
        # out before the picture does must not take the rest of the render with it.
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(target),
                        "-ss", f"{start:.3f}", "-t", f"{secs:.3f}", "-i", str(src),
                        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                        "-movflags", "+faststart", str(tmp)], check=True)
        os.replace(tmp, target)
    except (OSError, subprocess.CalledProcessError) as e:
        tmp.unlink(missing_ok=True)
        mark.unlink(missing_ok=True)
        log(f"could not put the clip's audio back: {e}")
        return
    mark.write_text(json.dumps({"from": src.name, "start": round(start, 3), "seconds": round(secs, 3)}),
                    encoding="utf-8")
    log(f"sound from {src.name} · {start:.2f}s → {start + secs:.2f}s")


def assemble(out_dir: str, fps: float, log=lambda s: None) -> Path:
    """frames/ -> one mp4 at `fps`; a run rendered on twos / threes (job.hold) holds each frame so the
    file plays at the clip's own rate and drops into its edit timeline. The clip's audio goes back on
    the end of it, since the file is meant to drop into that timeline and be heard.

    The file is named after the run (runs.video_target), so a folder of downloads says which render
    each one is rather than holding twenty files called video.mp4."""
    import runs                              # the engine is imported by runs, so this stays lazy

    out = Path(out_dir)
    target = runs.video_target(out)
    # Assembling again after the run was renamed would otherwise leave the old name beside the new
    # one, and a run folder holding two clips is a run folder that cannot say which is the render.
    for stale in out.glob("*.mp4"):
        if stale != target:
            stale.unlink(missing_ok=True)
    try:
        hold = max(1, int(json.loads((out / "job.json").read_text(encoding="utf-8")).get("hold", 1)))
    except (OSError, ValueError):
        hold = 1
    rate = ["-r", f"{fps * hold:g}"] if hold > 1 else []
    # The settings, into the comment tag: this file is what leaves the machine, and it should be
    # able to say what made it long after the run folder has gone. Through a file, not an argument
    # -- see stamp.mp4_args. The input order matters: the metadata is input 1, so it goes after the
    # frames and before the output.
    import stamp
    work = out / ".ffmeta"
    made = len(list((out / "frames").glob("*.png")))
    tag = stamp.mp4_args(stamp.block(out, frames=made), work)
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-framerate", f"{fps:g}", "-i", str(out / "frames" / "%06d.png"),
                        *tag, *rate, "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p",
                        "-movflags", "+faststart", str(target)],
                       check=True)
    finally:
        work.unlink(missing_ok=True)
    _restore_sound(out, target, log)
    return target
