"""The settings that made a picture, carried inside the picture.

A run folder is the long way round. It holds the settings in meta.json, but the thing you keep is
the file you dragged out of the stage -- onto an edit timeline, into a message, into a folder of
things that worked -- and that file used to arrive knowing nothing about itself. Months of runs
later the folder is gone or unfindable and the picture cannot say what made it.

So the settings travel inside the output, the way ComfyUI writes a workflow into a PNG: drop a
DWARP frame or a DWARP mp4 back on the page and the panel it came out of comes back.

Where it goes:
  PNG -- a zTXt chunk named "dwarp", written as the frame is saved, so it costs no second encode
         and no re-compression of the picture. zTXt rather than plain tEXt because the block is
         bigger than it looks -- a panel carrying motion tracks is 30 KB of JSON, and every frame
         of the render gets a copy -- and zTXt is the PNG format's own answer to that: deflate,
         decompressed by the reader without being asked. 30 KB becomes about 5, which is a tenth
         of a percent of the frame it rides in. Every viewer and editor ignores a chunk it does
         not know.
  MP4 -- the comment tag, written during the assemble that was happening anyway. NOT as a
         `-metadata comment=` argument: a 30 KB argument is past what Windows will accept on a
         command line (CreateProcess gives up at 32767 characters for the whole line), and the
         failure is a FileNotFoundError about the filename being too long, which says nothing
         about what actually happened. It goes in an ffmetadata file read as a second input
         instead, which has no size limit. It survives the remux that puts the clip's audio back
         (ffmpeg takes global metadata from the first input), and shows up as the Comment field in
         any player that lists one.

What travels is everything the run folder used to keep beside the picture, because once a run is a
single file in the date folder there is no beside:

  ui     the panel's own block, the thing "use settings" replays -- the settings as you set them
  job    the engine's resolved job (absolute paths, every default filled in). Not a duplicate of
         ui: it is what re-extracts the source frames, what says whether the run was on twos, and
         what the sound and the clip are read off
  label  what the run is called, fps, and how many frames it has, so the strip can draw a row for
         a run without opening the picture at all
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

KEY = "dwarp"                      # the PNG chunk's name, and the marker inside the JSON
VERSION = 1


def block(out_dir: str | Path, run_id: str = "", frames: int = 0) -> dict | None:
    """The travelling block of the run being written into `out_dir`, read off its own two files.

    None when there is nothing worth carrying -- the engine's cli writing into a scratch folder, or
    a run whose meta has not been written yet. Nothing downstream has to care: an unstamped file
    simply has no settings in it, which is what every file had before.
    """
    out = Path(out_dir)

    def load(name):
        try:
            return json.loads((out / name).read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None

    meta = load("meta.json") or {}
    ui = meta.get("ui")
    if not isinstance(ui, dict) or not ui:
        return None
    data = {KEY: VERSION, "run": run_id or out.name, "label": meta.get("label") or "",
            "fps": meta.get("fps") or 24, "ui": ui}
    if frames:
        data["frames"] = int(frames)
    job = load("job.json")
    if isinstance(job, dict) and job:
        data["job"] = job
    # What a writer wrote for this run. The prompt is the one thing that made it that is nowhere
    # else: it was never typed, the working folder goes when the run lands, and the log is five
    # hundred lines deep. A run that cannot say what made it is the thing all of this was for.
    try:
        said = (out / "prompts.txt").read_text(encoding="utf-8").strip()
    except OSError:
        said = ""
    if said:
        data["wrote"] = said[:8000]
    return data


def as_text(data: dict | None) -> str:
    """The block as the one line that goes in a chunk or a tag: compact, no newlines.

    Compact matters twice over. The mp4's comment is passed to ffmpeg as a single argument, and a
    newline in an argument is a newline in the ffmetadata it writes; and a pretty-printed block is
    three times the size for a human who is going to paste it into a JSON reader anyway.
    """
    return json.dumps(data, separators=(",", ":"), ensure_ascii=True) if data else ""


def png_info(data: dict | None):
    """A PngInfo carrying the block, to hand to Image.save(pnginfo=...), or None."""
    text = as_text(data)
    if not text:
        return None
    from PIL.PngImagePlugin import PngInfo
    info = PngInfo()
    info.add_text(KEY, text, zip=True)         # zTXt: deflated in the file, plain on the way out
    return info


def _ffmeta_escape(text: str) -> str:
    """ffmetadata reserves four characters in a value; a backslash lets them through."""
    for ch in "\\=;#":
        text = text.replace(ch, "\\" + ch)
    return text.replace("\n", "")             # compact JSON has none, but a value cannot hold one


def mp4_args(data: dict | None, work: Path, *, whole: bool = False) -> list[str]:
    """ffmpeg arguments that write the block into an mp4, as a second input.

    `work` is a path this writes the ffmetadata file to; the caller deletes it afterwards. The
    arguments go between the real input and the output: a second input, and `-map_metadata 1` to
    take the output's global metadata from it rather than from the first input.

    `whole` says the first input is a finished file being re-tagged rather than a folder of frames
    being encoded, so every stream it has comes across. Without it the mapping names the video
    alone, which is right for frames and silently drops the soundtrack of a finished clip.
    """
    text = as_text(data)
    if not text:
        return []
    try:
        work.write_text(";FFMETADATA1\ncomment=" + _ffmeta_escape(text) + "\n", encoding="utf-8")
    except OSError:
        return []                              # a stamp is never worth failing a render over
    return ["-f", "ffmetadata", "-i", str(work),
            "-map", "0" if whole else "0:v:0", "-map_metadata", "1"]


def read(path: str | Path) -> dict | None:
    """The settings inside a file someone has dropped on the page, or None if it carries none.

    Anything can be dropped here -- a clip off a camera, a still from somewhere else, a DWARP run
    from a year ago -- so every failure is the same answer: this file has no settings in it.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    text = ""
    if suffix in (".png", ".apng"):
        try:
            from PIL import Image
            with Image.open(path) as im:
                text = (getattr(im, "text", None) or {}).get(KEY, "")
        except Exception:                      # noqa: BLE001 -- a file that is not a readable PNG
            return None
    elif suffix in (".mp4", ".mov", ".m4v", ".mkv", ".webm"):
        try:
            out = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format_tags=comment",
                 "-of", "json", str(path)],
                capture_output=True, text=True, timeout=30, check=True).stdout
            text = ((json.loads(out).get("format") or {}).get("tags") or {}).get("comment", "")
        except Exception:                      # noqa: BLE001 -- not a video, no ffprobe, no tags
            return None
    else:
        return None
    if not text or KEY not in text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    # Someone else's comment field that happens to be JSON is not a DWARP stamp.
    return data if isinstance(data, dict) and data.get(KEY) and isinstance(data.get("ui"), dict) else None
