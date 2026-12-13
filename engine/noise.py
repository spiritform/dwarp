"""Noise as a layer: the kinds there are, and how each of the three compositors draws them.

Injecting noise is a different lever from raising Denoise. Denoise asks the model to invent more;
noise changes the pixels it is looking at -- and with the warp carrying paint forward, the grain
becomes structure the next frame elaborates. What it is made of therefore matters: per-pixel static
and slow fractal cloud are not the same instruction at all, and the first of them cannot be turned
into the second by blurring it, because a blur takes the grain's own edge away with it.

Nothing here is written to disk for a render. A noise layer used to be an mp4 drawn at the render's
size and length before you could see any of it, so a nudge of the grain dial was ffmpeg over the
whole clip and then a frame extraction after it -- for a layer whose entire content is `random()`.
It is generated at the moment it is composited instead, by whichever compositor is doing the
compositing:

  * the page draws it into a canvas, so the dials move under your hand at the frame rate;
  * the local render draws it with numpy, about a millisecond a frame, inside the per-frame stack;
  * the flatten hands ffmpeg an `-f lavfi` input, so the plate costs no pre-pass either.

Three implementations, so they have to agree about what the dials mean, and this module is where
that is written down: `feature_px` is how big the thing the noise is made of is, and grain is how
far it swings either side of mid grey. Every kind rests at mid grey, so a layer at Grain 0 is a
layer that is not there under overlay or soft light, and the dial opens it either side of that.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import numpy as np

# Each kind is one idea of what grain is, and says whether its own size is worth a dial -- static
# is per-pixel by definition and has nothing to set. Data, so another kind is an entry here, a
# branch in `draw` and a line in `lavfi`: the picker and the layer's dials both draw whatever this
# list says.
# How fast a kind's own clock runs, as a share of the fastest it goes. At the top a kind moves the
# way it always has -- a new draw every frame for the ones made of blocks, a cloud boiling at its
# own pace. At the bottom the clock stops and the whole clip is one frame of it, which is a layer
# the warp can carry forward instead of one it has to keep up with. Between, the clock is slowed:
# the hard kinds hold each draw for several frames, the soft ones simply boil more slowly.
# A solid has no clock and so no dial -- it is the same frame however long you look at it.
SPEED_DIAL = {"label": "speed", "default": 1.0,
              "note": "How fast it changes \u2014 a new draw every frame at the top, one frame "
                      "held for the whole clip at the bottom"}
PATTERNS = [
    {"id": "static", "label": "Static", "base": "grey", "scale": None,
     "speed": SPEED_DIAL,
     "note": "Per-pixel grain, redrawn every frame."},
    {"id": "cells", "label": "Cells", "base": "grey",
     "scale": {"label": "size", "default": 0.35, "note": "How big one block is"},
     "speed": SPEED_DIAL,
     "note": "Blocks of grey, hard-edged, redrawn every frame."},
    {"id": "boxes", "label": "Boxes", "base": "grey",
     "scale": {"label": "size", "default": 0.8, "note": "How big the biggest slab is"},
     "speed": SPEED_DIAL,
     "note": "Blocks at three sizes at once, the small ones inside the big."},
    {"id": "clouds", "label": "Clouds", "base": "grey",
     "scale": {"label": "size", "default": 0.5, "note": "How big the masses are"},
     "speed": SPEED_DIAL,
     "note": "Fractal noise boiling slowly: soft masses rather than grain."},
    {"id": "blobs", "label": "Blobs", "base": "grey",
     "scale": {"label": "size", "default": 0.45, "note": "How big the islands are"},
     "speed": SPEED_DIAL,
     "note": "The cloud cut at its middle: flat islands with a hard edge."},
    {"id": "lines", "label": "Lines", "base": "grey",
     "scale": {"label": "width", "default": 0.08, "note": "How deep a band is"},
     "speed": SPEED_DIAL,
     "note": "Whole rows at a time, the way a tape drops out."},
    # Not noise, and in here anyway: a solid is drawn the same way every one of these is -- no file,
    # no pre-pass, generated at the size of whatever it is going over by whichever compositor is
    # doing the compositing. That machinery is this module, so a second copy of it next door to say
    # "fill it in" would be the larger lie. `flat` is what keeps it out of the noise picker, where
    # a frame of one colour is not an answer to the question being asked.
    {"id": "solid", "label": "Solid", "base": "black", "scale": None, "flat": True,
     "colour": True,
     "level": {"label": "level", "default": 0.0,
               "note": "Black at the bottom of the dial, white at the top, every grey between"},
     "note": "One flat level, the whole frame \u2014 the floor of a stack."},
]
BY_ID = {p["id"]: p for p in PATTERNS}

# How big the thing the noise is made of is, as a share of the short side rather than in pixels, so
# a stack judged at preview size comes out the same when it is flattened four times larger -- the
# rule the blur dial already keeps. Squared, because the bottom of the dial is where the choosing
# happens: at 768 the travel from 0 to half the dial is 3 px to 45, and the top of it is a slab.
FEATURE_MIN, FEATURE_MAX = 0.004, 0.22
DRAW_VERSION = 2        # bump when a draw changes shape, so an old preview is not handed back


def spec(kind: str) -> dict:
    return BY_ID.get(str(kind or "").lower()) or PATTERNS[0]


def catalogue() -> dict:
    """What the picker and the layer's dials draw themselves from."""
    return {"patterns": PATTERNS}


def scale_default(kind: str) -> float:
    """Each kind rests where that kind looks like itself: cells at blocks, lines at hairlines."""
    s = spec(kind)["scale"]
    return float(s["default"]) if s else 0.0


def speed_default(kind: str) -> float:
    """How fast a kind rests. Every one of them at its own full rate: adding the dial should not
    have changed a single layer already made."""
    sp = spec(kind).get("speed")
    return float(sp["default"]) if sp else 1.0


def level_default(kind: str) -> float:
    """How light a flat layer rests at. Black: it is the floor of a stack far more often than the
    ceiling, and white over nothing is the one that looks like a bug."""
    lv = spec(kind).get("level")
    return float(lv["default"]) if lv else 0.0


def settings(row) -> dict:
    """A layer row as the generators read it. One place decides what a missing field means."""
    row = row if isinstance(row, dict) else {}
    kind = spec(row.get("nkind") or row.get("kind"))["id"]
    grain, scale, level = row.get("grain"), row.get("scale"), row.get("level")
    return {"kind": kind,
            "grain": min(1.0, max(0.0, 1.0 if grain is None else float(grain))),
            "scale": scale_default(kind) if scale is None else min(1.0, max(0.0, float(scale))),
            # Only a solid reads this, and only a solid is asked for it: the dial a kind does not
            # have is not drawn, so it has no value of its own to carry either.
            "level": level_default(kind) if level is None else min(1.0, max(0.0, float(level))),
            # A clock, not a quantity: 1 is the kind's own rate and 0 stops it.
            "speed": (speed_default(kind) if row.get("speed") is None
                      else min(1.0, max(0.0, float(row.get("speed"))))),
            # A solid is a colour, and black and white are two of them. Left off it is the grey the
            # level dial says, which is what every solid ever made was; set, it is that colour, and
            # the level has nothing left to decide. Opacity is still how much of it there is.
            "colour": colour(row.get("colour")),
            "seed": int(row.get("seed") or 0) & 0x7FFFFFFF}


def colour(raw) -> str:
    """#rrggbb, or "" for a solid that is still a grey. One place decides what counts as one."""
    v = str(raw or "").strip().lower()
    if len(v) == 4 and v.startswith("#") and all(c in "0123456789abcdef" for c in v[1:]):
        v = "#" + "".join(c + c for c in v[1:])          # #abc is a colour too
    ok = len(v) == 7 and v.startswith("#") and all(c in "0123456789abcdef" for c in v[1:])
    return v if ok else ""


def rgb(v: str) -> tuple:
    """A colour as three 0..1 floats."""
    v = colour(v) or "#000000"
    return tuple(int(v[i:i + 2], 16) / 255.0 for i in (1, 3, 5))


def feature_px(scale: float, width: int, height: int) -> int:
    """The size of one block, one band, or the finest detail in a cloud, at this frame size."""
    s = min(1.0, max(0.0, float(scale)))
    return max(2, int(round((FEATURE_MIN + (FEATURE_MAX - FEATURE_MIN) * s * s) * min(width, height))))


def lattice(kind: str, scale: float, width: int, height: int) -> tuple:
    """How many cells across and down a kind is drawn from. Lines are one column by definition:
    the whole row is one value, which is what makes them lines rather than blocks."""
    px = feature_px(scale, width, height)
    if kind == "lines":
        return 1, max(2, int(round(height / px)))
    return max(2, int(round(width / px))), max(2, int(round(height / px)))


CLOUD_STEP = 0.08       # how far a cloud's own clock moves per frame: a boil, not a flicker
CLOUD_GAIN = 1.7        # fbm keeps to the middle of its range; this opens it back out
BLOB_OCTAVES = 2        # fewer than a cloud: a threshold turns every wobble in the field into a
                        # wobble in the outline, and four octaves of that is a coastline, not a blob
BOX_OCTAVES = 3         # how many sizes of block a frame of Boxes is made of
BOX_GAIN = 1.53         # three independent lattices summed keep to the middle: 1 / sqrt(sum of the
                        # squared weights), so the stack swings as wide as one lattice on its own


def _lat(seed: int, o: int, i: int, gh: int, gw: int) -> np.ndarray:
    """One octave's lattice at one step of its clock, drawn from the seed and the step rather than
    carried forward from the frame before -- so any frame can be drawn on its own, which is what
    lets the page draw the frame you scrubbed to without drawing the hundred before it."""
    rng = np.random.default_rng((int(seed) & 0x7FFFFFFF, int(o), max(0, int(i))))
    return rng.random((gh, gw), dtype=np.float32)


def _clouds(width: int, height: int, cells: float, z: float, seed: int,
            octaves: int = 4) -> np.ndarray:
    """Octaves of value noise, each at half the amplitude and twice the frequency, lerped between
    two draws of each lattice so the field boils instead of flickering."""
    from engine.pulse import _up               # one value-noise upsample in this codebase, not two
    out = np.zeros((height, width), dtype=np.float32)
    amp, tot, g = 1.0, 0.0, max(1.0, float(cells))
    for o in range(max(1, int(octaves))):
        gw = max(2, int(round(g)))
        gh = max(2, int(round(g * height / max(1, width))))
        zo = z * (1.0 + 0.35 * o)              # each octave on its own clock: they part as they boil
        i0 = int(np.floor(zo))
        f = float(zo - i0)
        f = f * f * (3.0 - 2.0 * f)            # cells, not facets
        lat = _lat(seed, o, i0, gh, gw) * (1.0 - f) + _lat(seed, o, i0 + 1, gh, gw) * f
        out += amp * _up(lat, width, height)
        tot += amp
        amp *= 0.5
        g *= 2.0
    return out / max(1e-6, tot)


def draw(kind: str, width: int, height: int, *, i: int = 0, grain: float = 1.0,
         scale: float = -1.0, seed: int = 0, level: float = 0.0,
         colour: str = "", speed: float = 1.0) -> np.ndarray:
    """Frame `i` as 0..1 greys, mid grey at rest, drawn from nothing but these arguments.

    A solid with a colour on it comes back as h x w x 3 instead; everything downstream of here
    takes either, because a generated layer was always turned into an RGB frame anyway.
    """
    kind = spec(kind)["id"]
    if scale < 0:
        scale = scale_default(kind)
    i = max(0, int(i))
    speed = min(1.0, max(0.0, float(speed)))
    # The clock, slowed. A kind made of blocks is redrawn whole, so slowing it means holding each
    # draw for several frames -- `step` is which draw this frame is on, and at speed 0 it is always
    # the first. A kind made of a field has a continuous clock instead, so slowing it is simply a
    # shorter step through the field, and 0 stops it where it started.
    step = int(i * speed)
    z = i * CLOUD_STEP * speed
    if kind == "solid":
        # One level, every pixel, every frame. Grain says nothing here: there is nothing to swing,
        # and what a solid is for is to be the thing underneath. Its opacity is how much of it
        # there is, and its colour -- or, with none, its level -- is what it is.
        if globals()["colour"](colour):
            out = np.empty((height, width, 3), dtype=np.float32)
            out[..., :] = np.asarray(rgb(colour), dtype=np.float32)
            return out
        return np.full((height, width), min(1.0, max(0.0, float(level))), dtype=np.float32)
    if kind in ("clouds", "blobs"):
        # The lattice is counted off the finest detail rather than set outright: `cells` is how many
        # of the first octave fit across the frame, and four octaves ride on top of it -- so the
        # smallest thing in the picture is about the feature size, and the masses are a handful of
        # them across. Size therefore means the same thing to a blob as it does to a cloud.
        cells = min(48.0, max(1.0, min(width, height) / (feature_px(scale, width, height) * 4.0)))
        if kind == "blobs":
            # The same field, cut in two: above the line is white, below it black, so a soft mass
            # becomes an island with an edge. Nothing to open back out -- a cut field is already
            # the whole way to both ends, and grain is what brings it back toward grey.
            #
            # The line is the field's OWN average, not a half way mark. A handful of lattice points
            # is all a blob this size is made of, so the average of any one draw of them sits where
            # chance put it: cut at a fixed 0.5 and a seed that came up bright is a white frame with
            # two holes in it. Cut at the mean and half the frame is always islands, whatever the
            # seed and whatever frame of the boil you are on. All three compositors do this -- the
            # flatten gets the mean by scaling the field to one pixel and back.
            field = _clouds(width, height, cells, z, seed, BLOB_OCTAVES)
            out = (field > float(field.mean())).astype(np.float32)
        else:
            out = 0.5 + (_clouds(width, height, cells, z, seed) - 0.5) * CLOUD_GAIN
    elif kind == "boxes":
        # Cells at three sizes at once: each octave its own lattice at twice the count and half the
        # weight, none of them interpolated, so every edge in the frame is a hard one and the big
        # slabs have smaller ones sitting inside them. Size is the biggest of the three.
        gw, gh = lattice(kind, scale, width, height)
        out, amp, tot = np.zeros((height, width), dtype=np.float32), 1.0, 0.0
        for o in range(BOX_OCTAVES):
            lw, lh = min(width, max(2, gw << o)), min(height, max(2, gh << o))
            lat = np.random.default_rng((int(seed) & 0x7FFFFFFF, step, o)).random((lh, lw),
                                                                                 dtype=np.float32)
            out += amp * lat[np.arange(height) * lh // height][:, np.arange(width) * lw // width]
            tot += amp
            amp *= 0.5
        out = 0.5 + (out / max(1e-6, tot) - 0.5) * BOX_GAIN
    else:
        gw, gh = (width, height) if kind == "static" else lattice(kind, scale, width, height)
        rng = np.random.default_rng((int(seed) & 0x7FFFFFFF, step))
        lat = rng.random((gh, gw), dtype=np.float32)
        # Nearest-neighbour on purpose: a block with a soft edge is just blurred static, and the
        # point of these is that the warp has something with a shape to carry forward.
        out = lat[np.arange(height) * gh // height][:, np.arange(width) * gw // width]
    return np.clip(0.5 + (out - 0.5) * min(1.0, max(0.0, float(grain))), 0.0, 1.0).astype(np.float32)


# ------------------------------------------------------------------ the same thing, as ffmpeg
# The flatten is a filtergraph, so its noise has to be one too: an `-f lavfi` input generating
# frames as they are consumed, which costs no file and no pre-pass. ffmpeg's `noise` filter is the
# only per-pixel random it has that is fast (`geq=random(1)` is minutes over a clip), and on mid
# grey at alls=100 it swings about +/-50 -- so the expansion below is what turns that into the
# black-to-white the dial promises. This is not the numpy draw pixel for pixel; it is the same kind
# at the same size, which is all anyone can ask of noise.
NOISE_SWING = 50.0                     # what alls=100 is worth, measured


def _expand(gain: float) -> str:
    """Open the swing out to what grain asks for. The commas are escaped because this lands in a
    filtergraph, where a comma is the next filter."""
    k = max(0.01, min(12.0, float(gain)))
    return f"lutyuv=y='clip(128+(val-128)*{k:.4f}\\,0\\,255)'"


def lavfi(kind: str, width: int, height: int, fps: float, *, grain: float = 1.0,
          scale: float = -1.0, seed: int = 0, level: float = 0.0, colour: str = "",
          speed: float = 1.0) -> str:
    """This layer as a generated ffmpeg input, ready to hand to `-f lavfi -i`."""
    kind = spec(kind)["id"]
    if scale < 0:
        scale = scale_default(kind)
    fps = max(1.0, float(fps))
    speed = min(1.0, max(0.0, float(speed)))
    # A filtergraph slows a clock by generating at a slower rate and letting `fps` hold each frame
    # the rest of the way: `draw` is the rate a new one is made at, and the floor under it is what
    # speed 0 means here -- one frame every hundred seconds is one frame for any clip there is.
    draw_fps = max(0.01, fps * speed)
    hold = f"fps={fps:.6f}," if speed < 1 else ""
    if kind == "solid":
        want = globals()["colour"](colour)
        if want:
            # No format=gray on this one, for the obvious reason: the flatten's own _source puts it
            # into gbrp after the scale, so the colour survives all the way to the blend.
            return f"color=c=0x{want[1:]}:s={width}x{height}:r={fps:.6f}"
        v = int(round(min(1.0, max(0.0, float(level))) * 255.0))
        return (f"color=c=0x{v:02x}{v:02x}{v:02x}:s={width}x{height}:r={fps:.6f},format=gray")
    seed = int(seed) & 0x7FFFFFFF
    gain = (127.0 / NOISE_SWING) * min(1.0, max(0.0, float(grain)))
    src = f"noise=alls=100:allf=t+u:all_seed={seed}"
    if kind == "static":
        return (f"color=c=gray:s={width}x{height}:r={draw_fps:.6f},format=gray,{src},"
                f"{hold}{_expand(gain)}")
    gw, gh = lattice(kind, scale, width, height)
    if kind == "boxes":
        # Three lattices rather than one, each twice as fine and half as strong. A filtergraph can
        # hold all three: one labelled chain per octave and a blend between them, carrying the
        # weight of everything blended so far, with the last output left unlabelled -- which is the
        # one the lavfi input hands over as its stream.
        graph, prev, carried, amp = [], None, 0.0, 1.0
        for o in range(BOX_OCTAVES):
            lw, lh = min(width, max(2, gw << o)), min(height, max(2, gh << o))
            graph.append(f"color=c=gray:s={lw}x{lh}:r={draw_fps:.6f},format=gray,"
                         f"noise=alls=100:allf=t+u:all_seed={(seed + o * 7919) & 0x7FFFFFFF},"
                         f"scale={width}:{height}:flags=neighbor[b{o}]")
            if prev is None:
                prev, carried = f"b{o}", amp
            else:
                a, b = carried / (carried + amp), amp / (carried + amp)
                carried += amp
                last = o == BOX_OCTAVES - 1
                graph.append(f"[{prev}][b{o}]blend=all_expr='A*{a:.4f}+B*{b:.4f}',format=gray"
                             + (f",{hold}{_expand(gain * BOX_GAIN)}" if last else f"[m{o}]"))
                prev = f"m{o}"
            amp *= 0.5
        return ";".join(graph)
    if kind in ("clouds", "blobs"):
        # A boil, not a flicker: the lattice is drawn at its own slow rate and the frames between
        # are the average of the ones either side, which is a crossfade from one field to the next.
        # Averaging two independent fields costs about a third of the swing, hence the extra gain.
        # The field's own clock, slowed the same way -- and the crossfade grows to match it, since
        # tmix is what carries one draw of the lattice into the next. It runs at lattice size, a
        # few hundred bytes a frame, so a long window costs nothing worth counting; the cap is only
        # there so a stopped clock asks for a window rather than a buffer.
        rate = max(0.01, fps * CLOUD_STEP * speed)
        span = max(2, min(600, int(round(fps / rate))))
        if kind == "blobs":
            # Drawn at the size of the masses rather than of the grain, grown, and cut only then:
            # a field cut while it is small is a staircase by the time it has been scaled up.
            # The frame scaled to a single pixel by area averaging IS its mean, and blown back up
            # it is that mean under every pixel -- so `gt` against it cuts the field at its own
            # average, which is what the other two compositors do with one call to mean().
            # A threshold does not care how wide the swing was, so there is no gain to put back;
            # the lut after it is only grain bringing the two tones back toward grey.
            k = 127.0 * min(1.0, max(0.0, float(grain)))
            return (f"color=c=gray:s={max(2, gw // 4)}x{max(2, gh // 4)}:r={rate:.6f},format=gray,"
                    f"{src},fps={fps:.6f},tmix=frames={span},"
                    f"scale={width}:{height}:flags=bicubic,split[f][d];"
                    f"[d]scale=1:1:flags=area,scale={width}:{height}:flags=neighbor[m];"
                    f"[f][m]blend=all_expr='gt(A\\,B)*255',format=gray,"
                    f"lutyuv=y='128+(gt(val\\,128)*2-1)*{k:.3f}'")
        return (f"color=c=gray:s={gw}x{gh}:r={rate:.6f},format=gray,{src},"
                f"fps={fps:.6f},tmix=frames={span},{_expand(gain * 1.45)},"
                f"scale={width}:{height}:flags=bicubic")
    # cells and lines: a tiny lattice blown up with no interpolation at all
    return (f"color=c=gray:s={max(2, gw)}x{gh}:r={draw_fps:.6f},format=gray,{src},"
            f"{hold}{_expand(gain)},scale={width}:{height}:flags=neighbor")


# ------------------------------------------------------------------ a clip of it, for the picker
def clip(dest_dir: Path, *, kind: str = "static", width: int = 768, height: int = 768,
         frames: int = 124, fps: float = 24.0, grain: float = 1.0, scale: float = -1.0,
         seed: int = 0, speed: float = 1.0) -> dict:
    """One kind written out as an mp4. Nothing in a render asks for this any more -- a noise layer
    is generated where it is composited -- but the picker's cards are little loops, and a loop is a
    file. Named after what is in it, so the same ask is made once."""
    p = spec(kind)
    width, height = max(16, int(width)) & ~1, max(16, int(height)) & ~1
    frames, fps = max(1, int(frames)), max(1.0, float(fps))
    grain = min(1.0, max(0.05, float(grain)))
    if scale < 0:
        scale = scale_default(p["id"])
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    speed = min(1.0, max(0.0, float(speed)))
    key = (f"{p['id']}|{width}x{height}|{frames}|{fps:.4f}|{grain:.3f}|{scale:.3f}|"
           f"{speed:.3f}|{int(seed)}|{DRAW_VERSION}")
    out = dest_dir / f"noise-{p['id']}-{hashlib.sha1(key.encode()).hexdigest()[:6]}.mp4"
    if not (out.is_file() and out.stat().st_size):
        # ffmpeg writes to a part file and the finished clip is moved into place, because the name
        # is also the cache: anything else asking for this one checks `out.is_file()` and a file
        # being written passes that check happily. os.replace is atomic, so a reader sees either
        # nothing or the whole thing.
        tmp = out.with_name(out.name + ".part.mp4")   # still an mp4: ffmpeg reads the container off the name
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray",
               "-s", f"{width}x{height}", "-r", f"{fps:.4f}", "-i", "-",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "14", "-preset", "veryfast", str(tmp)]
        pipe = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for i in range(frames):
                g = draw(p["id"], width, height, i=i, grain=grain, scale=scale, seed=seed,
                         speed=speed)
                pipe.stdin.write((g * 255.0).astype(np.uint8).tobytes())
        finally:
            pipe.stdin.close()
            err = pipe.stderr.read().decode("utf-8", "replace")
            pipe.wait()
        if pipe.returncode or not (tmp.is_file() and tmp.stat().st_size):
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"ffmpeg could not write the noise: {err.strip()[:200] or 'no output'}")
        os.replace(tmp, out)
    return {"path": str(out), "name": out.name, "kind": p["id"], "label": p["label"],
            "width": width, "height": height, "frames": frames, "fps": round(fps, 3),
            "grain": round(grain, 3), "scale": round(scale, 3), "speed": round(speed, 3)}


PREVIEW_W, PREVIEW_H, PREVIEW_FRAMES = 256, 144, 32


def preview(dest_dir: Path, kind: str = "static", width: int = PREVIEW_W,
            height: int = PREVIEW_H) -> Path:
    """One kind as a small loop for the picker. Grain is left at the top of the dial here and the
    size at the kind's own default: the card is showing you what the kind looks like, not what you
    have it set to."""
    p = spec(kind)
    width = max(32, min(640, int(width))) & ~1
    height = max(32, min(640, int(height))) & ~1
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / f"{p['id']}-{width}x{height}-v{DRAW_VERSION}.mp4"
    if out.is_file() and out.stat().st_size:
        return out
    made = clip(dest_dir, kind=p["id"], width=width, height=height, frames=PREVIEW_FRAMES,
                fps=24.0, grain=1.0)
    Path(made["path"]).replace(out)
    return out
