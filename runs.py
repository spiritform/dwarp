"""Run folders on disk.

Engine runs:   renders/<YYYYMMDD>/<name>_<seed>_<n>.mp4   — ONE FILE. A finished run is not a
               folder: it is the thing it made, sitting in the day it was made on, carrying its
               own settings inside it (stamp.py). A run that painted a single frame is a .png.
               Six thousand runs used to be six thousand folders to open one at a time; now a
               day is a list of files you can sort, drag out and delete in Explorer.
               Everything else a run used to keep is working files, and working files are
               derived — so they live in renders/.work/<n>/ (frames/, src/, control/<kind>/,
               layers/, guide_src/, shape_src/, debug/) while the render runs, and go when it
               ends. Looking at a finished run again unpacks it back there from its own mp4.
               Also outside the day folders, for the same reason: renders/.thumbs (the strip's
               pictures), renders/.hidden.json (runs taken off the list), renders/.trash.
Older runs:    renders/<YYYYMMDD>/<n>/ and renders/<n>/ — folders, as runs were made until
               2026-12-12. Read exactly as they always were; nothing rewrites them.
               The mp4 is named after the run -- see video_target. Runs made before that are called
               video.mp4, and VibeWarp's warpbox.mp4; nothing reads either name directly.
               A run is still named by its number alone — the day folder is only where it sits, so a
               run keeps its id when the folders are tidied, and runs made before the day folders
               existed still lie flat in renders/<n>/ and are found exactly the same way.
Legacy runs:   renders/warpbox/<n>/  (made by VibeWarp) — listed read-only as id "v<n>".
Deleted runs:  renders/.trash/ — a purge moves the folder there whole (one rename) and a background
               thread empties the bin, so deleting a hundred runs is as quick as deleting one.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
RENDERS = HERE / "renders"
LEGACY = RENDERS / "warpbox"
TRASH = RENDERS / ".trash"
# Everything that is not a run's own output lives outside the day folders, so that a day folder is
# a list of renders and nothing else.
WORK = RENDERS / ".work"                 # where a render builds, and where a finished run unpacks
THUMBS = RENDERS / ".thumbs"             # the strip's pictures, one jpg per run per layer per frame
HIDDEN_FILE = RENDERS / ".hidden.json"   # runs taken off the list; the file itself stays
# A finished run on disk: <label>_<seed>_<id>.<ext>. video_target builds the name and the id is
# always its last field, so the file can be read back as a run without opening it.
_OUT = re.compile(r"_(\d+)\.(?:mp4|png)$", re.I)
_OUT_EXT = (".mp4", ".png")
_LEGACY_FRAME = re.compile(r"^warpbox\(\d+\)_(\d+)\.png$")
_DAY = re.compile(r"^20\d{6}$")          # a day folder, 20261125


class RunNotFound(Exception):
    pass


# ------------------------------------------------------------------ where a run lives
# A run's id is its number; the folder it sits in is not part of it. New runs go under the day they
# were made, older ones lie flat in renders/, and both are found through one index built from a
# single listing — so nothing else in DWARP has to know which layout a run is in, and a run keeps
# its id (and every link, label and source_run pointing at it) when the folders are tidied.
_INDEX: dict[str, Path] = {}
_INDEX_AT = 0.0
_INDEX_LOCK = threading.Lock()


def _is_day(path: Path) -> bool:
    """A day folder, not a run that happens to be numbered like one: a run carries its own files."""
    return not any((path / f).exists() for f in ("meta.json", "job.json", "frames"))


# What the scan already learned about each run that is a file: its time and its size. A directory
# listing on Windows carries the stat with it, so this costs nothing here -- and it saves the
# catalog stat-ing every run again. Two thousand of those on a spinning disk is ten seconds, paid
# on the first open of All runs after every restart.
_STAT: dict[str, tuple[float, float]] = {}


def _scan() -> dict[str, Path]:
    """Run id -> the thing it is: a file for a run made since runs became files, a folder for one
    made before that, and the working folder for one that is being rendered right now."""
    found: dict[str, Path] = {}
    stats: dict[str, tuple[float, float]] = {}
    if not RENDERS.is_dir():
        return found
    with os.scandir(RENDERS) as it:
        for e in it:
            if not e.is_dir() or not e.name.isdigit():
                continue
            path = Path(e.path)
            if _DAY.match(e.name) and _is_day(path):
                with os.scandir(path) as day:
                    for d in day:
                        if d.is_dir() and d.name.isdigit():
                            found[d.name] = Path(d.path)          # a run from before the flattening
                        elif d.is_file() and (m := _OUT.search(d.name)):
                            found[m.group(1)] = Path(d.path)      # a run, which is to say a render
                            try:
                                st = d.stat()                     # free: the listing fetched it
                                stats[m.group(1)] = (st.st_mtime, float(st.st_size))
                            except OSError:
                                pass
            else:
                found[e.name] = path
    # A render in progress is a folder in .work with no output yet. It is a run the moment it is
    # claimed -- the page follows it, the strip shows it filling -- so it is in the index too. A
    # finished run that has been unpacked to be looked at has BOTH, and the output wins: the file
    # is the run, .work is only scaffolding put back.
    with os.scandir(WORK) if WORK.is_dir() else _nothing() as it:
        for e in it:
            if e.is_dir() and e.name.isdigit():
                found.setdefault(e.name, Path(e.path))
    _STAT.clear()
    _STAT.update(stats)
    return found


def index(fresh: bool = False) -> dict[str, Path]:
    """Run id -> folder. Built on demand; a miss rebuilds it once (a run can arrive from the engine,
    or be moved, while the server is up) but not oftener than once a second."""
    global _INDEX_AT
    with _INDEX_LOCK:
        if fresh or not _INDEX:
            _INDEX.clear()
            _INDEX.update(_scan())
            _INDEX_AT = time.time()
        return dict(_INDEX)


def run_path(run_id: str) -> Path:
    """What this run IS on disk: its file, or — for a run made before the flattening, or one being
    rendered now — its folder. Everything that asks where a run lives comes through here."""
    if re.fullmatch(r"v\d+", run_id):
        path = LEGACY / run_id[1:]
        if not path.is_dir():
            raise RunNotFound(run_id)
        return path
    if not re.fullmatch(r"\d+", run_id):
        raise RunNotFound(run_id)
    path = _INDEX.get(run_id) or index().get(run_id)
    if path is None or not path.exists():
        if time.time() - _INDEX_AT > 1.0:           # don't rescan once per miss in a tight loop
            path = index(fresh=True).get(run_id)
        if path is None or not path.exists():
            raise RunNotFound(run_id)
    return path


def is_flat(run_id: str) -> bool:
    """Is this run a single file? (A run made before the flattening is a folder and is not.)"""
    try:
        return run_path(run_id).is_file()
    except RunNotFound:
        return False


def work_dir(run_id: str) -> Path:
    """Where this run's working files are, or would be. For a run that is a file that is a folder
    in .work, which may or may not exist -- empty means nobody has asked to look inside it yet."""
    return WORK / str(run_id)


def run_dir(run_id: str) -> Path:
    """The folder holding this run's working files.

    For a folder run that is the run itself, as it always was. For a run that is a file it is the
    working folder, which is where the same frames/, src/ and control/ would be if it has been
    unpacked -- so everything that reads those keeps reading them from one place, and simply finds
    nothing when the run has not been unpacked. unpack() is what puts them there.
    """
    path = run_path(run_id)
    return work_dir(run_id) if path.is_file() else path


def is_legacy(run_id: str) -> bool:
    return run_id.startswith("v")


def day_dir(when: float | None = None) -> Path:
    """Today's folder, made if it isn't there."""
    path = RENDERS / time.strftime("%Y%m%d", time.localtime(when))
    path.mkdir(parents=True, exist_ok=True)
    return path


def new_run() -> tuple[str, Path]:
    """The next run id, and the folder it builds in.

    It builds in .work, not in the day folder: a render in progress is scaffolding until it has
    made something, and the day folder is for the things that were made. finish() is what moves
    the output up into the day and takes the scaffolding away.
    """
    RENDERS.mkdir(exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    with _INDEX_LOCK:
        _INDEX.clear()
        _INDEX.update(_scan())                  # the highest number on disk, not the highest we remember
        n = str(max((int(k) for k in _INDEX), default=-1) + 1)
        path = WORK / n
        path.mkdir(exist_ok=True)
        _INDEX[n] = path
    return n, path


def finish(run_id: str) -> Path | None:
    """End a run: its output moves into the day folder and becomes the run; the scaffolding goes.

    What moves is the mp4 the assembler made, or -- for a render that painted a single frame, which
    gets no mp4 -- that one PNG. It is stamped on the way out with everything the run folder used
    to hold beside it (the panel, the resolved job, the label, the rate, the frame count), because
    after this there is no beside: the file is the whole run.

    Returns where it landed, or None if the run made nothing to keep (a render cancelled before the
    first frame, or one that failed) -- in which case the working folder is left exactly as it is,
    since a run that produced nothing is one you may want to look at the inside of.
    """
    import stamp

    work = work_dir(run_id)
    if not work.is_dir():
        return None
    frames = sorted((work / "frames").glob("*.png")) if (work / "frames").is_dir() else []
    made = video_path(run_id)
    if not made and len(frames) == 1:
        made = frames[0]
    elif not made:
        return None
    block = stamp.block(work, run_id=run_id, frames=len(frames) or 1)
    day = day_dir()
    dest = day / (file_stem(read_meta(run_id), str(run_id)) + made.suffix.lower())
    try:
        if made.suffix.lower() == ".png":
            # A still is re-stamped as it is copied: the block it was written with, mid-render, did
            # not know how many frames the run would turn out to have or whether it kept its sound.
            from PIL import Image
            with Image.open(made) as im:
                im.load()
                im.save(dest, format="PNG", pnginfo=stamp.png_info(block))
        elif block is not None and _unstamped(made):
            # An adopted video -- an upscale, a smooth, a reverse, a track visualiser -- was
            # written by ffmpeg or came down from the cloud, so nothing stamped it on the way.
            # It gets its block here, as a stream copy: after this the file is the only record
            # the run has, and a run that cannot say what made it is the thing this was all for.
            meta = work / ".ffmeta"
            try:
                tag = stamp.mp4_args(block, meta, whole=True)
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(made), *tag,
                                "-c", "copy", "-movflags", "+faststart", str(dest)], check=True)
            finally:
                meta.unlink(missing_ok=True)
            made.unlink(missing_ok=True)
        else:
            os.replace(made, dest)         # the mp4 was stamped as it was assembled
    except (OSError, subprocess.CalledProcessError):
        return None
    with _INDEX_LOCK:
        _INDEX[str(run_id)] = dest
    _SIZES.pop(str(run_id), None)
    shutil.rmtree(work, ignore_errors=True)
    return dest


def _unstamped(path: Path) -> bool:
    import stamp
    return stamp.read(path) is None


def unpack(run_id: str) -> bool:
    """Put a finished run's frames back, so it can be scrubbed, refined, enhanced or re-assembled.

    The whole case for a run being one file is that everything else about it can be made again, and
    this is the making again: one ffmpeg pass turns the mp4 back into the frames the stage reads,
    into the same .work/<id>/frames the render wrote them from. A second or two, once, and from
    then on the run behaves exactly as it did the day it was made.

    What does NOT come back is the source frames and the hint maps -- those needed the clip and the
    detectors, not the render. The Source view rebuilds its own frames from the clip (rebuild_init),
    and the hint maps are gone for good, which is what "working files" means.

    True if the frames are there afterwards. A folder run is already unpacked by definition.
    """
    try:
        path = run_path(run_id)
    except RunNotFound:
        return False
    if path.is_dir():
        return True
    work = work_dir(run_id)
    fdir = work / "frames"
    if fdir.is_dir() and any(fdir.glob("*.png")):
        return True
    _trim_work(keep=str(run_id))
    fdir.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".png":              # a single frame: it IS frame 0
        shutil.copyfile(path, fdir / "000000.png")
        return True
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(path),
                        "-start_number", "0", str(fdir / "%06d.png")], check=True)
    except (OSError, subprocess.CalledProcessError):
        return False
    return any(fdir.glob("*.png"))


def unpack_at(path: str | Path) -> bool:
    """Put back the frames of whichever run a path inside .work belongs to.

    Things that point into a run's working folder outlive the folder: the Refine panel hands the
    page a frames/ path and the page sends it back whenever you press Render, and by then three
    other runs may have been opened. The path says which run it is -- .work/<id>/... -- so the
    answer is to unpack that run rather than to tell you the frames are gone.
    """
    try:
        rel = Path(path).resolve().relative_to(WORK.resolve())
    except (ValueError, OSError, TypeError):
        return False
    rid = rel.parts[0] if rel.parts else ""
    return unpack(rid) if rid.isdigit() else False


WORK_KEEP = 3           # how many finished runs stay unpacked: the one you are on, and a step back


def tidy_work() -> None:
    """Clear out .work at startup.

    Nothing in there is ever the only copy of anything EXCEPT the frames of a render that never
    finished -- the machine went down, or it failed part way -- and those cost real time and are
    still a run on the strip. So the rule is simply: a working folder with painted frames stays, a
    working folder without them is scaffolding for a render that made nothing and goes.

    Only at startup, when no render is going. The caches of finished runs are thinned separately,
    as they are made (_trim_work).
    """
    try:
        with os.scandir(WORK) as it:
            there = [(e.name, Path(e.path)) for e in it if e.is_dir()]
    except OSError:
        return
    for name, path in there:
        frames = path / "frames"
        if not name.isdigit() or not (frames.is_dir() and any(frames.glob("*.png"))):
            shutil.rmtree(path, ignore_errors=True)
    index(fresh=True)                          # a run whose folder just went is not a run
    _trim_work()


def _trim_work(keep: str = "") -> None:
    """Keep .work small. Unpacked frames are a cache of the mp4 beside them, so the oldest go once
    there are a few of them -- but never a run that has no file yet, which is a render in progress
    and is not a cache of anything."""
    try:
        with os.scandir(WORK) as it:
            mine = [(e.stat().st_mtime, e.name, Path(e.path)) for e in it if e.is_dir() and e.name.isdigit()]
    except OSError:
        return
    # Only a cache may go, and a folder is a cache only if everything in it can be made again.
    # A folder whose run has no file is a render that never finished, and its frames are the only
    # copy. A folder holding post/ is an enhance at work, or its finished output waiting to be
    # promoted to a run of its own -- also the only copy. Everything else is frames unpacked from
    # the mp4 sitting beside it, and a path into one that has gone is answered by unpack_at.
    spare = [m for m in mine
             if m[1] != str(keep) and is_flat(m[1]) and not (m[2] / "post").exists()]
    spare.sort(reverse=True)
    for _, _, path in spare[max(0, WORK_KEEP - 1):]:
        shutil.rmtree(path, ignore_errors=True)


# ------------------------------------------------------------------ meta
# A run that is a file keeps in the file what a run folder kept in meta.json and job.json. Reading
# that means opening the picture (ffprobe for an mp4), so it is remembered against the file's own
# time: a finished run never changes, and the strip asks about it over and over.
_STAMPS: dict[str, tuple[float, dict]] = {}


def stamp_of(run_id: str) -> dict:
    """Everything a run that is a file carries inside it, or {} for a run that is a folder."""
    import stamp

    try:
        path = run_path(run_id)
    except RunNotFound:
        return {}
    if not path.is_file():
        return {}
    try:
        when = path.stat().st_mtime
    except OSError:
        return {}
    known = _STAMPS.get(run_id)
    if known and known[0] == when:
        return known[1]
    found = stamp.read(path) or {}
    _STAMPS[run_id] = (when, found)
    return found


def read_job(run_id: str) -> dict:
    """The engine's resolved job: out of job.json for a folder run, out of the file for a flat one."""
    if is_flat(run_id):
        job = stamp_of(run_id).get("job")
        return job if isinstance(job, dict) else {}
    try:
        return json.loads((run_dir(run_id) / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}


def read_meta(run_id: str) -> dict:
    if is_flat(run_id):
        got = stamp_of(run_id)
        return {"label": got.get("label", ""), "ui": got.get("ui") or {},
                "fps": got.get("fps") or 24} if got else {}
    path = run_dir(run_id)
    if is_legacy(run_id):
        ui = json.loads((path / "warpbox.json").read_text(encoding="utf-8")) if (path / "warpbox.json").is_file() else {}
        lab = path / ".vibewarp-label"          # where VibeWarp kept run labels
        label = lab.read_text(encoding="utf-8").strip() if lab.is_file() else ""
        return {"label": label, "ui": ui}
    f = path / "meta.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}


def write_meta(run_id: str, **fields) -> dict:
    meta = read_meta(run_id)
    meta.update(fields)
    if is_flat(run_id):
        _restamp(run_id, meta)
        return meta
    path = run_dir(run_id)
    path.mkdir(parents=True, exist_ok=True)     # a render claims its id before it writes anything
    if is_legacy(run_id):
        if "ui" in fields:
            (path / "warpbox.json").write_text(json.dumps(fields["ui"], indent=2), encoding="utf-8")
        if "label" in fields:
            (path / ".vibewarp-label").write_text(fields["label"] or "", encoding="utf-8")
    else:
        (path / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def _restamp(run_id: str, meta: dict) -> bool:
    """Write changed settings back into a run that is a file. Renaming a run and giving a run its
    settings back are the two things that still change one after it is finished.

    The picture is not touched: an mp4 is remuxed (a stream copy, and the comment tag replaced), a
    PNG is written out again with a new chunk. Nothing is re-encoded either way.
    """
    import stamp

    path = run_path(run_id)
    got = dict(stamp_of(run_id))
    got.update({stamp.KEY: stamp.VERSION, "run": str(run_id), "label": meta.get("label", ""),
                "fps": meta.get("fps") or got.get("fps") or 24, "ui": meta.get("ui") or {}})
    tmp = path.with_suffix(".restamp" + path.suffix)
    try:
        if path.suffix.lower() == ".png":
            from PIL import Image
            with Image.open(path) as im:
                im.load()
                im.save(tmp, format="PNG", pnginfo=stamp.png_info(got))
        else:
            work = path.with_suffix(".ffmeta")
            try:
                tag = stamp.mp4_args(got, work, whole=True)   # a finished file: keep its sound
                if not tag:
                    return False
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(path), *tag,
                                "-c", "copy", "-movflags", "+faststart", str(tmp)], check=True)   # tag is whole=True
            finally:
                path.with_suffix(".ffmeta").unlink(missing_ok=True)
        os.replace(tmp, path)
    except (OSError, ValueError, subprocess.CalledProcessError):
        Path(tmp).unlink(missing_ok=True)
        return False
    _STAMPS.pop(run_id, None)
    return True


# ------------------------------------------------------------------ asking a file about itself
def probe_field(src: Path | str, *args: str) -> str:
    """One ffprobe field, or "" if ffprobe has nothing to say about it. Here rather than in the
    engine because the engine, post and the registry all need to ask, and asking must not cost a
    torch import."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", *args, "-of", "default=nw=1:nk=1", str(src)],
                           capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return ""
    lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
    return lines[0] if lines else ""


def has_audio(src: Path | str) -> bool:
    """Does this file carry a soundtrack?"""
    return bool(probe_field(src, "-select_streams", "a:0", "-show_entries", "stream=codec_name"))


def adopt(video: Path, *, came: str, verb: str, detail: str = "", rate: float = 24.0,
          ui: dict | None = None, source: str = "", move: bool = True) -> str:
    """Take a finished video and make it a run of its own.

    Anything DWARP produces that you would want to scrub, thumbnail or compare belongs in the strip
    rather than in a row of file chips: an upscale, a smooth, the track visualiser a motion graph
    writes. It gets its own frames so the card has a picture and the transport works, and a label
    naming what it came from — "upscale · wanmove" beside the "wanmove · render" that made it.
    """
    from engine.cloud import extract          # runs.py is imported by the engine, so this stays lazy

    rid, path = new_run()
    try:
        # The meta goes down first: the file is named after the run, so the run has to know what it
        # is before there is anything to call its clip.
        write_meta(rid, label=f"{verb} · {came}".strip(" · "), fps=float(rate),
                   ui={**(ui or {}), "kind": verb, "source_run": source, "post": detail})
        dest = video_target(path, rid)
        shutil.move(str(video), str(dest)) if move else shutil.copy2(str(video), str(dest))
        extract(dest, path / "frames")
        # It arrives as a finished file: if there is sound on it, the run says so, the same way the
        # assembler marks a render it has put the clip's audio back on.
        if has_audio(dest):
            (path / "sound.json").write_text(json.dumps({"from": "adopted"}), encoding="utf-8")
        # An upscale is a run like any other, so it ends the way a render ends: the video moves up
        # into the day folder carrying its settings, and the frames it was given stay behind as the
        # working copy until something needs the room.
        finish(rid)
    except BaseException:
        shutil.rmtree(path, ignore_errors=True)    # a half-made run in the list is worse than none
        raise
    return rid


def reverse(run_id: str) -> str:
    """The run played backwards, as a run of its own. Returns its id.

    Built from the frames rather than with ffmpeg's `reverse` filter, which holds every decoded
    frame in memory at once -- a few hundred frames of a big render is gigabytes, and the whole
    point of a reverse is that it costs nothing to try. The frames are fed to ffmpeg backwards
    down a pipe instead: one frame in hand at a time however long the run is, and exactly as many
    frames out as went in. (The concat demuxer would do it too, but its "name the last file twice"
    idiom -- which is how it gives the final entry a duration -- lands as one extra frame under a
    constant rate, and a reverse that is a frame longer than the thing it reversed is wrong.)

    The sound comes back reversed too when there is any: a clip played backwards with its audio
    still running forwards is not the thing anyone asked for.
    """
    if not unpack(run_id):
        raise RunNotFound(f"Run {run_id} has no frames to reverse")
    frames = sorted(output_frames(run_id).items())
    if len(frames) < 2:
        raise ValueError("a single frame has nothing to reverse")
    rate = fps(run_id)
    work = work_dir(run_id)
    work.mkdir(parents=True, exist_ok=True)
    made = work / "reversed.mp4"
    try:
        proc = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-y", "-framerate", f"{rate:g}", "-f", "image2pipe",
             "-i", "-", "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p",
             "-movflags", "+faststart", str(made)], stdin=subprocess.PIPE)
        try:
            for _, path in reversed(frames):
                proc.stdin.write(path.read_bytes())
        finally:
            proc.stdin.close()
        if proc.wait() != 0:
            raise subprocess.CalledProcessError(proc.returncode, "ffmpeg")
        src = video_path(run_id)
        if src and has_sound(run_id):
            withsnd = work / "reversed-snd.mp4"
            try:
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(made), "-i", str(src),
                                "-filter_complex", "[1:a]areverse[a]", "-map", "0:v:0", "-map", "[a]",
                                "-c:v", "copy", "-c:a", "aac", "-shortest",
                                "-movflags", "+faststart", str(withsnd)], check=True)
                os.replace(withsnd, made)
            except (OSError, subprocess.CalledProcessError):
                withsnd.unlink(missing_ok=True)    # the picture is the point; sound is not worth failing over
        ui = read_meta(run_id).get("ui") or {}
        return adopt(made, came=came_from(run_id), verb="reverse", rate=rate,
                     ui=ui, source=str(run_id))
    finally:
        made.unlink(missing_ok=True)               # adopt moves it; this is for the paths that failed


def came_from(run_id: str) -> str:
    """What to call a run in the label of something made out of it: "wanmove · render" -> "wanmove"."""
    try:
        label = (read_meta(run_id).get("label") or "").split(" · ")[0].strip()
    except (RunNotFound, OSError, ValueError):
        label = ""
    return label or run_id


# ------------------------------------------------------------------ frames / layers
def output_frames(run_id: str) -> dict[int, Path]:
    path = run_dir(run_id)
    if not is_legacy(run_id):
        return {int(p.stem): p for p in (path / "frames").glob("*.png")} if (path / "frames").is_dir() else {}
    found = {}
    for p in path.glob("*.png"):
        m = _LEGACY_FRAME.match(p.name)
        if m:
            found[int(m.group(1))] = p
    return found


def init_frames(run_id: str) -> dict[int, Path]:
    path = run_dir(run_id)
    if not is_legacy(run_id):
        return {int(p.stem): p for p in (path / "src").glob("*.jpg")} if (path / "src").is_dir() else {}
    # VibeWarp numbers extracted frames from 1
    vf = path / "video_frames"
    return {int(p.stem) - 1: p for p in vf.glob("*.jpg")} if vf.is_dir() else {}


# ControlNet hints the engine saved per frame: control/<kind>/NNNNNN.jpg -> layer "control_<kind>"
CONTROL_LABELS = {"depth": "Depth", "softedge": "Edge", "hed": "Edge", "openpose": "Pose", "canny": "Canny", "lineart": "Lineart",
                  "scribble": "Scribble", "tile": "Tile", "diff": "Diff", "shape": "Shape", "qr": "QR Code Monster"}   # diff = the DepthDiff per-pixel strength mask


def control_frames(run_id: str, kind: str) -> dict[int, Path]:
    d = run_dir(run_id) / "control" / kind
    if kind not in CONTROL_LABELS or is_legacy(run_id) or not d.is_dir():
        return {}
    return {int(p.stem): p for p in d.glob("*.jpg")}


def rebuild_init(run_id: str, frame: int) -> Path | None:
    """One source frame of a swept run, cut out of the clip again.

    src/ is the clip re-extracted at render size, so a sweep can take it: it is a copy of something
    that is still on disk. What reads it -- the Split view's underlay, the live Diff over a run --
    asks a frame at a time, and a frame at a time is what ffmpeg is good at. So the frame comes
    back on demand, into the folder it came out of, where the next sweep will find it again.

    Two runs cannot be rebuilt this way, and say so instead of guessing: one whose source was a
    layer stack (src/ held the composite, not the clip, and one ffmpeg call cannot make it again),
    and one with no clip at all (Text -> Video). The clip itself may also simply be gone.
    """
    try:
        job = read_job(run_id)
    except RunNotFound:
        return None
    if not job:
        return None
    video = job.get("video") or ""
    if job.get("layers") or job.get("t2v_frames") or not video or not os.path.isfile(video):
        return None
    nth = max(1, int(job.get("nth") or 1))
    at = (int(job.get("frame_start") or 0) + max(0, frame)) * nth     # the clip frame this run frame is
    dest = run_dir(run_id) / "src" / f"{frame:06d}.jpg"
    from engine.warp import scale_vf
    vf = f"select=eq(n\\,{at})," + scale_vf(int(job.get("width") or 512), int(job.get("height") or 512),
                                            job.get("fit") or "stretch")
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Written to a .tmp name, not .tmp.jpg: a render extracting into the same src/ lists it with
    # glob("*.jpg"), and a half-written .tmp.jpg would be picked up and then vanish under the rename,
    # failing the render with "No such file …000001.tmp.jpg". .tmp doesn't match the glob (nor the
    # int(stem) that init_frames does), so the two threads no longer collide over this folder.
    # ...which leaves ffmpeg with no extension to guess a muxer from ("Unable to choose an output
    # format for ...000000.tmp"), so the format is named here instead. Without it every request for
    # a swept run's source frame failed, and the stage asks again on every repaint: a console full
    # of red and never a frame.
    tmp = dest.with_suffix(".tmp")
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", video, "-vf", vf, "-frames:v", "1",
                        "-q:v", "2", "-f", "image2", "-c:v", "mjpeg", str(tmp)], check=True)
        os.replace(tmp, dest)
    except (OSError, subprocess.CalledProcessError):
        Path(tmp).unlink(missing_ok=True)
        return None
    return dest if dest.is_file() else None


def layer_path(run_id: str, layer: str, frame: int) -> Path | None:
    if layer.startswith("control_"):
        return control_frames(run_id, layer[len("control_"):]).get(frame)
    frames =output_frames(run_id) if layer == "output" else init_frames(run_id) if layer == "init" else {}
    found = frames.get(frame)
    # A swept run has no src/ until something asks for one of its frames. The hints cannot come
    # back the same way -- re-deriving those means running the detectors, which means the card.
    if not found and layer == "init" and not is_legacy(run_id):
        return rebuild_init(run_id, frame)
    return found


def thumbnail(run_id: str, layer: str, frame: int) -> Path | None:
    """The strip's picture of one frame, drawn once and kept in renders/.thumbs.

    Outside the run, because a run is a file now and a picture of it cannot live inside it -- and
    because the strip asks for hundreds of these at a time, which is the one thing that must never
    need a run unpacked. For a run that is a file the frame is read straight out of it: a still IS
    the picture, and an mp4 is seeked to.
    """
    dest = THUMBS / f"{run_id}_{layer}_{frame:06d}.jpg"
    own = None
    try:
        own = run_path(run_id)
    except RunNotFound:
        return None
    flat = own.is_file()
    src = None
    if layer == "output" and flat:
        src = own if own.suffix.lower() == ".png" else None
    elif layer == "output" and not is_legacy(run_id):   # the usual case: the file by name, no listing of every frame
        src = run_dir(run_id) / "frames" / f"{frame:06d}.png"
        src = src if src.is_file() else None
    else:
        src = layer_path(run_id, layer, frame)
    when = own.stat().st_mtime if (flat and src is None) else (src.stat().st_mtime if src else 0.0)
    if dest.is_file() and when and dest.stat().st_mtime >= when:
        return dest
    THUMBS.mkdir(parents=True, exist_ok=True)
    if src is None:
        # An mp4: one frame out of it, without unpacking the whole run for a 320 px picture.
        if not flat or own.suffix.lower() != ".mp4" or layer != "output":
            return None
        tmp = dest.with_suffix(".part.jpg")
        try:
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(own),
                            "-vf", f"select=eq(n\\,{max(0, frame)}),scale=320:320:"
                                   "force_original_aspect_ratio=decrease",
                            "-frames:v", "1", "-q:v", "4", str(tmp)], check=True)
            os.replace(tmp, dest)
        except (OSError, subprocess.CalledProcessError):
            Path(tmp).unlink(missing_ok=True)
            return None
        return dest if dest.is_file() else None
    img = Image.open(src).convert("RGB")
    img.thumbnail((320, 320))
    img.save(dest, quality=84)
    return dest


def _slug(text: str) -> str:
    """A label as a filename: letters and digits kept, everything between them a single dash.

    Plain ASCII, because this name is also sent as a header and copied onto whatever filesystem the
    download lands on -- an accented label should not be the reason a file arrives mangled.
    """
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(text)).strip("-.")


def video_target(path: Path, run_id: str = "") -> Path:
    """What this run's mp4 should be called on disk.

    Two thousand runs used to mean two thousand files called video.mp4. Drag one onto an edit
    timeline, or download three to compare them, and nothing on screen says which is which -- the
    name has to carry it, because by then the folder it came out of is gone. So the file is named
    after the run: what made it, the seed that made it, and the run's own number, which is what the
    strip shows and what the folder is called. "raw-render_1884273891_2955.mp4".

    Read off the run's own meta, so an upscale is called upscale-raw_... without anything having to
    be told what it is. A folder with no meta yet -- the engine's cli writing into a scratch dir --
    falls back to its own name, and failing that to video.mp4, which is what it always was.
    """
    path = Path(path)
    meta = {}
    try:
        meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        pass
    return path / (file_stem(meta, run_id or path.name) + ".mp4")


def file_stem(meta: dict, run_id: str) -> str:
    """The name a run's file carries: what made it, the seed, and the run's own number.

    Taken from a meta rather than from a folder, because a finished run has no folder to read one
    out of -- it sits in the day folder beside every other render, and the name is the only thing
    on screen that says which is which.
    """
    seed = (meta.get("ui") or {}).get("seed")
    bits = [_slug(meta.get("label") or ""),
            _slug(seed) if isinstance(seed, (int, float, str)) and str(seed).strip() else "",
            _slug(run_id)]
    return ("_".join(b for b in bits if b))[:120] or "video"


def video_path(run_id: str) -> Path | None:
    """The run's mp4, whatever it ended up called.

    The name is the run's, not a fixed word, so this looks for a file rather than for a name: one
    mp4 lives in a run folder (an enhance's outputs are in post/), and the newest wins if a rename
    ever left two behind.
    """
    try:
        own = run_path(run_id)
    except RunNotFound:
        return None
    if own.is_file():                              # a run that IS its video
        return own if own.suffix.lower() == ".mp4" else None
    path = run_dir(run_id)
    if not path.is_dir():
        return None
    for name in ("video.mp4", "warpbox.mp4"):      # what runs were called before, and VibeWarp's
        if (path / name).is_file():
            return path / name
    found = [p for p in path.glob("*.mp4") if p.is_file()]
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


def rename_video(run_id: str) -> Path | None:
    """Put the run's mp4 back in step with its label, after the label has been changed.

    The name is made from the label, so renaming a run and leaving the file called after the old one
    is a file that lies about itself. Nothing depends on it working: video_path finds the clip
    either way, so a file that is open elsewhere is simply left alone.
    """
    if is_flat(run_id):
        # The run IS the file, so a rename moves the run. The label it is named after lives inside
        # it too, and was written there by write_meta before this was called.
        src = run_path(run_id)
        dest = src.with_name(file_stem(read_meta(run_id), str(run_id)) + src.suffix)
        if src == dest:
            return src
        try:
            os.replace(src, dest)
        except OSError:
            return src
        with _INDEX_LOCK:
            _INDEX[str(run_id)] = dest
        _STAMPS.pop(run_id, None)
        for stale in work_dir(run_id).glob("*.gif"):
            stale.unlink(missing_ok=True)
        return dest
    src = video_path(run_id)
    dest = video_target(run_dir(run_id), run_id)
    if not src or src == dest:
        return src
    try:
        os.replace(src, dest)
    except OSError:
        return src                                 # locked, or on a drive that said no
    for stale in run_dir(run_id).glob("*.gif"):    # drawn from the mp4 and named after it
        stale.unlink(missing_ok=True)
    return dest


GIF_WIDE = 640          # the long side a shared gif is drawn at: a gif is a thing people paste


def gif_path(run_id: str, *, wide: int = GIF_WIDE) -> Path:
    """The run as a looping gif, built on demand and kept beside its mp4.

    It is made from video.mp4 rather than from the frames, so every timing decision the assembler
    already made -- the clip's own rate, a run held on twos or threes, where the trim started, a
    render stopped half way -- is baked into it and the gif cannot drift from the file you would
    have downloaded. A gif has no sound, so a run with a soundtrack simply loses it.

    Two passes over the clip: palettegen reads it and chooses 256 colours for the whole thing,
    paletteuse maps the frames onto them. That is the difference between a gif that looks like the
    render and one that looks like 1996. The dither is ordered rather than error-diffused because
    error diffusion re-rolls its noise every frame -- it crawls on screen, and since each frame then
    differs everywhere it also roughly doubles the file.
    """
    src = video_path(run_id)
    if not src:
        raise RunNotFound(f"Run {run_id} has no video to make a gif from")
    wide = max(64, min(1920, int(wide or GIF_WIDE)))
    # Into the working folder: a gif is drawn from the mp4 on demand and is as disposable as the
    # frames are, and the day folder is for renders.
    hold = run_dir(run_id)
    hold.mkdir(parents=True, exist_ok=True)
    target = hold / f"{src.stem}_{wide}.gif"
    if target.is_file() and target.stat().st_mtime >= src.stat().st_mtime:
        return target                      # still the same mp4 underneath it
    w = int(probe_field(src, "-select_streams", "v:0", "-show_entries", "stream=width") or 0)
    h = int(probe_field(src, "-select_streams", "v:0", "-show_entries", "stream=height") or 0)
    # Fit the long side, and never enlarge: a 384 px run makes a 384 px gif.
    fit = (f"scale={wide}:-1:flags=lanczos," if w >= h else f"scale=-1:{wide}:flags=lanczos,") \
        if max(w, h) > wide else ""
    tmp = target.with_suffix(".tmp.gif")
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-an", "-filter_complex",
             f"[0:v]{fit}split[a][b];[a]palettegen[p];[b][p]paletteuse=dither=bayer:bayer_scale=3",
             "-loop", "0", str(tmp)], check=True)
        os.replace(tmp, target)
    except (OSError, subprocess.CalledProcessError) as e:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg could not make a gif: {e}") from e
    return target


# ------------------------------------------------------------------ listing
def timing(run_id: str) -> dict | None:
    """Where the run's frames sit in its clip: frame n is source frame (frame_start + n) * nth, at the
    clip's fps — so the viewer can show clip time, the keyframe lane's units. None for old runs."""
    job = read_job(run_id)
    if not job:
        return None
    nth = max(1, int(job.get("nth", 1)))
    src = (((read_meta(run_id).get("ui") or {}).get("clip") or {}).get("source") or {}).get("fps")
    if job.get("t2v_frames"):                 # text -> video: its own clock, not the panel's clip
        src = None
    return {"frame_start": int(job.get("frame_start", 0)), "nth": nth, "fps": float(src or fps(run_id) * nth),
            "video": job.get("video", ""), "shape": job.get("shape", ""), "shape_start": int(job.get("shape_start", 0))}


def has_sound(run_id: str) -> bool:
    """Does the run's mp4 carry audio? A cloud render's soundtrack comes down with the picture. A
    local render is assembled from PNGs, which are silent -- but the clip's own audio goes back on
    at the end, and when it does the assembler leaves sound.json behind to say so."""
    if is_flat(run_id):
        # Asked of the file. The mp4 is stamped while it is being assembled, which is before the
        # clip's audio goes back on it, so a flag written then would be wrong exactly when it
        # matters. One ffprobe, and the strip remembers the answer in the run's row.
        own = run_path(run_id)
        return own.suffix.lower() == ".mp4" and has_audio(own)
    if (run_dir(run_id) / "sound.json").is_file():
        return True
    job = read_job(run_id)
    return job.get("family") in ("comfy", "h3") and job.get("h3_sound", True)


def describe(run_id: str) -> dict:
    out, init = output_frames(run_id), init_frames(run_id)
    return {"run": run_id, "timing": timing(run_id), "layers": [
        {"id": "output", "label": "Output", "frames": sorted(out)},
        {"id": "init", "label": "Source", "frames": sorted(init)},
    ] + [{"id": f"control_{kind}", "label": label, "frames": sorted(frames)}
         for kind, label in CONTROL_LABELS.items() if (frames := control_frames(run_id, kind))]}


def fps(run_id: str, meta: dict | None = None) -> float:
    """The run's playback rate: saved at submit; older runs derive it from the clip (Preview = every 2nd frame)."""
    meta = read_meta(run_id) if meta is None else meta
    if meta.get("fps"):
        return float(meta["fps"])
    ui = meta.get("ui") or {}
    src = ((ui.get("clip") or {}).get("source") or {}).get("fps") or 24
    return src / (2 if ui.get("kind") == "test" else 1)


_ROWS: dict[str, tuple[tuple, dict]] = {}      # run id -> (the times it was read at, its strip row)
_CARDS: dict[str, tuple[tuple, dict]] = {}     # run id -> (the times it was read at, its catalog entry)
_ROWS_FILE = RENDERS / ".rows.json"
_ROWS_LOCK = threading.Lock()
_ROWS_LOADED = False
_ROWS_DIRTY = False


def _rows_load() -> None:
    """Bring the strip's rows and the grid's cards back from the last time the server ran.

    The memo above already spares a finished run from being re-read, but it lives in the process:
    every restart threw away every row and rebuilt the strip from nothing. That is cheap on an SSD
    and dreadful on a spinning disk over USB, which is where a renders folder usually ends up --
    a thousand runs meant enumerating every frame of every one of them before the page had a strip
    to draw, and each of those is a seek -- the grid pays it over every run, hidden ones included.
    Kept here, a cold start reads one file and then only stats the few things each entry is keyed
    on; no run folder is listed unless its key moved.

    The key does all the work of deciding what is still true, so a stale or hand-edited file costs
    correctness nothing: a row whose key no longer matches is simply rebuilt, as it would have been.
    """
    global _ROWS_LOADED
    if _ROWS_LOADED:
        return
    _ROWS_LOADED = True                        # a broken file is read once, not once per request
    try:
        saved = json.loads(_ROWS_FILE.read_text(encoding="utf-8"))
        if saved.get("v") != 2:
            return
        for memo, name in ((_ROWS, "rows"), (_CARDS, "cards")):
            for rid, pair in (saved.get(name) or {}).items():
                memo.setdefault(rid, (tuple(pair["key"]), pair["row"]))
    except (OSError, ValueError, TypeError, KeyError):
        pass                                   # no file yet, or one from another version: rebuild


def _rows_save() -> None:
    """Write the rows out, atomically, and only when they have moved."""
    global _ROWS_DIRTY
    if not _ROWS_DIRTY:
        return
    _ROWS_DIRTY = False
    tmp = _ROWS_FILE.with_suffix(".json.part")
    try:
        out = {"v": 2}                     # 2: the rows carry video_name
        for memo, name in ((_ROWS, "rows"), (_CARDS, "cards")):
            out[name] = {rid: {"key": list(key), "row": row} for rid, (key, row) in memo.items()}
        tmp.write_text(json.dumps(out), encoding="utf-8")
        os.replace(tmp, _ROWS_FILE)            # a reader sees the old file or the new one, never half
    except OSError:
        tmp.unlink(missing_ok=True)            # a full or read-only disk: the strip still works


def _frames_at(run_id: str) -> tuple[int, int | None, float]:
    """How many output frames a run has, which is its last, and when the newest was written -- in a
    single directory read. Asking with glob and then a stat per frame meant 4,855 questions to the
    disk to draw a strip of 232 cards; a DirEntry already carries the times it was listed with, and
    on Windows carrying them costs nothing at all."""
    if is_flat(run_id):
        # Written into the file when the run finished, so a strip of six thousand rows never opens
        # one of them. A file from before the count was carried says one frame, and a still is one.
        own = run_path(run_id)
        n = max(1, int(stamp_of(run_id).get("frames") or 1))
        return n, n - 1, own.stat().st_mtime
    path = run_dir(run_id)
    if is_legacy(run_id):                      # VibeWarp runs: frames sit loose in the run folder
        frames = output_frames(run_id)
        times = [p.stat().st_mtime for p in frames.values()]
        return len(frames), (max(frames) if frames else None), (max(times) if times else 0.0)
    fdir = path / "frames"
    count, last, newest = 0, None, 0.0
    with os.scandir(fdir) if fdir.is_dir() else _nothing() as it:
        for e in it:
            if not e.name.endswith(".png") or not e.name[:-4].isdigit():
                continue
            count += 1
            n = int(e.name[:-4])
            if last is None or n > last:
                last = n
            when = e.stat().st_mtime
            if when > newest:
                newest = when
    return count, last, newest


def summary(run_id: str) -> dict:
    path = run_path(run_id)
    flat = path.is_file()
    video = video_path(run_id)
    # A finished run never changes again, and the strip is rebuilt from nothing after every render --
    # so this used to re-read every run's meta.json and job.json, and stat every frame of every run,
    # to say exactly what it had said a moment earlier. The row is kept against the times of the four
    # things it is made of: a run pays again only when one of them moves.
    key = ((_mtime(path), path.stat().st_size, 0.0, 0.0, 0.0) if flat else
           (_mtime(path), _mtime(path / "frames"), _mtime(path / "meta.json"),
            _mtime(path / "job.json"), video.stat().st_mtime if video else 0.0))
    known = _ROWS.get(run_id)
    if known and known[0] == key:
        return known[1]
    count, last, newest = _frames_at(run_id)
    meta = read_meta(run_id)
    # The shape it was painted at, off its own job. A card that says 16:9 · 512 tells you more at a
    # glance than the minute it finished does. Older runs and VibeWarp ones have no job to ask and
    # get no size rather than a guess at one.
    job = read_job(run_id)
    width, height = int(job.get("width") or 0), int(job.get("height") or 0)
    row = {
        "id": run_id, "label": meta.get("label", ""), "modified": newest or path.stat().st_mtime,
        "frames": count, "last_frame": last,
        "width": width or None, "height": height or None,
        "prompt": (meta.get("ui") or {}).get("prompt", ""),
        "video_available": bool(video), "video_modified": video.stat().st_mtime if video else None,
        # What the file is actually called, so a download is saved under the name the run folder
        # uses rather than under a second convention the page made up for itself.
        "video_name": video.name if video else None,
        "legacy": is_legacy(run_id), "fps": fps(run_id, meta),
        "sound": bool(video) and has_sound(run_id),
        "seed": (meta.get("ui") or {}).get("seed"),
    }
    global _ROWS_DIRTY
    _ROWS[run_id] = (key, row)
    _ROWS_DIRTY = True
    return row


def list_runs() -> list[dict]:
    global _ROWS_DIRTY
    with _ROWS_LOCK:
        _rows_load()
    ids = list(index(fresh=True))
    if LEGACY.is_dir():
        ids += ["v" + p.name for p in LEGACY.iterdir() if p.is_dir() and p.name.isdigit()]
    runs = []
    for rid in ids:
        try:
            if is_hidden(rid):
                continue
            runs.append(summary(rid))
        except (RunNotFound, OSError):
            pass
    for gone in set(_ROWS) - set(ids):         # a deleted run does not keep its row forever
        _ROWS.pop(gone, None)
        _ROWS_DIRTY = True
    with _ROWS_LOCK:
        _rows_save()
    return sorted(runs, key=lambda r: r["modified"], reverse=True)


HIDDEN = ".hidden"                         # a folder run's marker, still read for older runs
# A run that is a file has nowhere to put a marker inside it, and a marker beside it would be the
# clutter this was all meant to get rid of. So the hidden ones are one list, read once and kept.
_HIDDEN: set[str] | None = None


def _hidden_set() -> set[str]:
    global _HIDDEN
    if _HIDDEN is None:
        try:
            got = json.loads(HIDDEN_FILE.read_text(encoding="utf-8"))
            _HIDDEN = {str(x) for x in got} if isinstance(got, list) else set()
        except (OSError, ValueError, TypeError):
            _HIDDEN = set()
    return _HIDDEN


def _hidden_save() -> None:
    try:
        HIDDEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        HIDDEN_FILE.write_text(json.dumps(sorted(_hidden_set())), encoding="utf-8")
    except OSError:
        pass                                   # a read-only disk: the run is hidden for this session


def hide(run_id: str) -> None:
    """Take a run off the list. Nothing is deleted: the file stays exactly where it is, and putting
    the run back is taking it off this list."""
    _hidden_set().add(str(run_id))
    _hidden_save()
    try:
        if not is_flat(run_id):
            (run_dir(run_id) / HIDDEN).touch()
    except (RunNotFound, OSError):
        pass


def is_hidden(run_id: str) -> bool:
    if str(run_id) in _hidden_set():
        return True
    try:
        return not is_flat(run_id) and (run_dir(run_id) / HIDDEN).exists()
    except RunNotFound:
        return False


def unhide(run_id: str) -> None:
    """Put a hidden run back on the list."""
    if str(run_id) in _hidden_set():
        _hidden_set().discard(str(run_id))
        _hidden_save()
    try:
        if not is_flat(run_id):
            (run_dir(run_id) / HIDDEN).unlink(missing_ok=True)
    except (RunNotFound, OSError):
        pass


# ------------------------------------------------------------------ the Runs section: every run, sizes, delete
def _kind(meta: dict) -> str:
    kind = (meta.get("ui") or {}).get("kind") or ""
    if not kind and str(meta.get("label", "")).startswith("refine"):
        kind = "refine"
    return kind


class _nothing:
    def __enter__(self): return iter(())
    def __exit__(self, *a): return False


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def catalog() -> list[dict]:
    """Every run, hidden ones too, kept light (no per-frame stat) so a thousand runs list quickly."""
    global _ROWS_DIRTY
    with _ROWS_LOCK:
        _rows_load()
    out = []
    ids = list(index(fresh=True))
    ids += ["v" + p.name for p in LEGACY.iterdir() if p.is_dir() and p.name.isdigit()] if LEGACY.is_dir() else []
    for rid in ids:
        try:
            own = run_path(rid)
            flat = own.is_file()
            # A finished run never changes again, so its whole card is remembered against the times of
            # the only things that could change it. That is what makes the second open of the Runs
            # section instant rather than a thousand folders read through again. A run that is a file
            # is keyed on the file; a folder run on when its frames were written (the folder's own
            # time moves with thumbnails and hiding).
            if flat:
                # from the scan that just listed it, where there is one: see _STAT
                key = _STAT.get(rid)
                if key is None:
                    st = own.stat()
                    key = (st.st_mtime, float(st.st_size))
            else:
                fdir = own / "frames"
                when = next((f for f in (fdir, own / "meta.json") if f.exists()), own)
                key = (when.stat().st_mtime, _mtime(own / "meta.json"))
            known = _CARDS.get(rid)
            if known and known[0] == key:
                out.append({**known[1], "hidden": is_hidden(rid)})
                continue
            meta = read_meta(rid)
            if flat:                               # its length is written inside it: nothing is opened
                n = max(1, int(stamp_of(rid).get("frames") or 1))
                frames = [n - 1] if n else []
                count = n
            elif is_legacy(rid):
                frames = sorted(output_frames(rid))
                count = len(frames)
            else:                                  # a plain listing: far quicker than glob over a thousand runs
                with os.scandir(fdir) if fdir.is_dir() else _nothing() as it:
                    frames = sorted(int(e.name[:-4]) for e in it if e.name.endswith(".png") and e.name[:-4].isdigit())
                count = len(frames)
            card = {"id": rid, "label": meta.get("label", ""), "kind": _kind(meta), "frames": count,
                    "last_frame": frames[-1] if frames else None, "modified": key[0], "legacy": is_legacy(rid)}
            _CARDS[rid] = (key, card)
            _ROWS_DIRTY = True
            out.append({**card, "hidden": is_hidden(rid)})
        except (RunNotFound, OSError, ValueError):
            pass
    for gone in set(_CARDS) - set(ids):
        _CARDS.pop(gone, None)
        _ROWS_DIRTY = True
    with _ROWS_LOCK:
        _rows_save()
    # latest first by run number (new runs count up); old VibeWarp runs after
    return sorted(out, key=lambda r: (not r["legacy"], int(r["id"].lstrip("v"))), reverse=True)


def run_size(run_id: str) -> int:
    """What this run costs on disk: the size of its file, or of its folder. Its unpacked frames are
    not counted -- they are a cache of the file and go on their own."""
    try:
        return dir_size(run_path(run_id))
    except (RunNotFound, OSError):
        return 0


def dir_size(path: Path) -> int:
    if path.is_file():                         # a run that is a file: its size is the whole of it
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total, stack = 0, [path]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size   # from the directory listing on Windows
                    except OSError:
                        pass
        except OSError:
            pass
    return total


# Sizes are counted in a background thread (a thousand folders of frames take a while on a hard disk), kept
# in renders/.sizes.json so the next start shows them at once; a run is re-counted when its frames change.
_SIZES: dict[str, tuple[float, int]] = {}
_SIZER: threading.Thread | None = None
_SIZES_FILE = ".sizes.json"


def _load_sizes() -> None:
    try:
        saved = json.loads((RENDERS / _SIZES_FILE).read_text(encoding="utf-8"))
        _SIZES.update({k: (float(v[0]), int(v[1])) for k, v in saved.items()})
    except (OSError, ValueError, TypeError, IndexError):
        pass


def _count_sizes() -> None:
    live = set()
    for r in catalog():
        live.add(r["id"])
        known = _SIZES.get(r["id"])
        if known and known[0] == r["modified"]:
            continue
        try:
            _SIZES[r["id"]] = (r["modified"], run_size(r["id"]))
        except RunNotFound:
            pass
    for gone in set(_SIZES) - live:              # deleted outside DWARP
        _SIZES.pop(gone, None)
    try:
        (RENDERS / _SIZES_FILE).write_text(json.dumps(_SIZES), encoding="utf-8")
    except OSError:
        pass


def sizes(recount: bool = False) -> dict:
    """Bytes per run as far as counted; done once no count is running. recount (asked by the Runs section a
    moment after it opens) starts a pass over new or changed runs; plain calls only report."""
    global _SIZER
    if not _SIZES and _SIZER is None:
        _load_sizes()
    if recount and (_SIZER is None or not _SIZER.is_alive()):
        _SIZER = threading.Thread(target=_count_sizes, daemon=True)
        _SIZER.start()
    return {"sizes": {rid: b for rid, (_, b) in list(_SIZES.items())}, "done": _SIZER is None or not _SIZER.is_alive()}


def _force(func, p, _exc):                     # read-only files (Windows) would stop rmtree
    os.chmod(p, stat.S_IWRITE)
    func(p)


_BINMAN: threading.Thread | None = None


def _empty_now() -> None:
    while True:
        try:
            with os.scandir(TRASH) as it:
                doomed = [Path(e.path) for e in it]
        except OSError:
            return
        went = False
        for p in doomed:
            try:
                shutil.rmtree(p, onexc=_force) if p.is_dir() else p.unlink()
                went = True
            except OSError:
                pass      # something still holds it: leave it, the next purge or the next start tries again
        if not went:      # the bin is empty, or what is left will not go
            return


def empty_trash() -> None:
    """Clear renders/.trash in the background. Called after a purge, and once at startup so a bin left
    behind by a crash (or by quitting mid-delete) is cleared the next time DWARP runs."""
    global _BINMAN
    if _BINMAN is None or not _BINMAN.is_alive():
        _BINMAN = threading.Thread(target=_empty_now, daemon=True)
        _BINMAN.start()


# ------------------------------------------------------------------ the scaffolding
# What a render builds on the way to its frames, as opposed to what it produces. Every one of these
# is derived: src/ is the clip re-extracted at render size, control/ is the hints the detectors drew
# off those frames, layers/ is the stack's own clips cut up, guide_src/ and shape_src/ are second
# clips cut the same way, and debug/ is a developer's snapshots. Rendering the same job again makes
# all of it again.
SCAFFOLD = ("src", "control", "debug", "layers", "guide_src", "shape_src")
def sweep(run_id: str) -> int:
    """Take a finished run down to what it made: its frames, its mp4 and its settings. Bytes freed.

    DWARP is a thing you try things on. A session is tens or hundreds of runs, nearly all of them
    thrown away a minute after they are looked at -- and each one was keeping a full second copy of
    the clip at render size, a hint image per frame per net, and ten full-size debug PNGs, several
    times the mp4 they sat next to. None of it is output. All of it comes back if the run is
    rendered again, and it is only ever looked at through the stage.

    So it goes as soon as the render that made it is over, leaving a folder that holds the work
    and nothing else. Moved to the bin rather than deleted, which is one rename however many
    thousands of files are in there; the emptier gets to them in its own time.

    Frames stay. They are the render at full quality, the mp4 is a compressed copy of them, and
    refine, enhance and re-assembly all read them. Nothing made before any of this existed is
    swept: this is called on a run as that run finishes, and never on the ones already on disk.
    """
    try:
        path = run_path(run_id)
    except RunNotFound:
        return 0
    if path.is_file():
        return 0            # a run that is a file has no scaffolding: finish() took it already
    freed = 0
    TRASH.mkdir(parents=True, exist_ok=True)
    moved = False
    for name in SCAFFOLD:
        d = path / name
        if not d.is_dir():
            continue
        try:
            freed += dir_size(d)
            os.rename(d, TRASH / f"{run_id}-{name}-{int(time.time() * 1000):x}")
            moved = True
        except OSError:
            try:
                shutil.rmtree(d, onexc=_force)
                moved = True
            except OSError:
                pass            # something holds a file in it open: leave it, the next run tries again
    if moved:
        global _ROWS_DIRTY
        _SIZES.pop(run_id, None)               # its size on disk is not what it was
        _CARDS.pop(run_id, None)
        _ROWS.pop(run_id, None)
        _ROWS_DIRTY = True                     # and neither is the row that was saved for it
        empty_trash()
    return freed


def purge(run_id: str) -> int:
    """Delete a run's folder from disk for good. Returns the bytes freed. Old VibeWarp runs are read-only.

    The folder is moved into renders/.trash and a background thread empties the bin, because a run is
    thousands of PNGs and deleting a stack of them takes minutes — minutes you would otherwise spend
    watching a Runs section that cannot answer. The move is one rename, so the run is gone from every
    listing the instant you confirm it, and whether the bytes have left the disk yet is the disk's
    own business. If a run cannot be moved (something still holds a file in it open) it is deleted
    where it lies, the slow way, exactly as it always was.
    """
    if is_legacy(run_id):
        raise PermissionError("old VibeWarp runs are read-only")
    path = run_path(run_id)
    # Its unpacked frames go with it -- but a run that has not landed yet IS its working folder,
    # and deleting that first left nothing for the move below to move: the delete reported a
    # failure, the page put the card back, and the render it stood for was already gone.
    if work_dir(run_id) != path:
        shutil.rmtree(work_dir(run_id), ignore_errors=True)
    _STAMPS.pop(run_id, None)
    for stale in THUMBS.glob(f"{run_id}_*.jpg"):
        stale.unlink(missing_ok=True)
    freed = _SIZES.pop(run_id, (0, None))[1]
    if freed is None:
        freed = dir_size(path)
    global _ROWS_DIRTY
    _CARDS.pop(run_id, None)
    _ROWS.pop(run_id, None)
    _ROWS_DIRTY = True                         # the saved copy must not outlive the run
    try:
        TRASH.mkdir(parents=True, exist_ok=True)
        os.rename(path, TRASH / f"{run_id}-{int(time.time() * 1000):x}")
    except OSError:
        shutil.rmtree(path, onexc=_force)
    else:
        with _INDEX_LOCK:
            _INDEX.pop(run_id, None)
        if _DAY.match(path.parent.name):
            try:
                path.parent.rmdir()        # the last run of that day: don't leave the empty folder
            except OSError:
                pass
        empty_trash()
    return freed
