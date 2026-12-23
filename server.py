"""DWARP server: the page, the render queue, run history and post-processing.

    .venv\\Scripts\\python server.py [--port 8013] [--no-browser]
"""
from __future__ import annotations

# The console window is empty until uvicorn binds, and a silent black window reads as a hang --
# which is exactly what it looked like while torch was being imported at start-up. Say something.
if __name__ == "__main__":
    print("DWARP starting…", flush=True)

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import uuid
import webbrowser
from pathlib import Path
from threading import Timer

# huggingface_hub attaches any token cached on the machine (~/.cache/huggingface/token) to every
# request -- even for the public repos DWARP fetches from: the depth model and the controlnet_aux
# detectors (MiDaS, PiDiNet, HED, Lineart), whose from_pretrained takes no token argument to opt out.
# An expired token left by some other project then turns a free download into a 401. We never need
# auth, so disable implicit tokens process-wide before anything imports huggingface_hub; renders run
# as threads in this process (jobs.py), so they inherit it. constants.py reads this at import.
os.environ.setdefault("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import modelscan  # noqa: E402
import post  # noqa: E402
import runs  # noqa: E402
import shapelib  # noqa: E402
import stamp  # noqa: E402
import downloads  # noqa: E402
from jobs import TERMINAL, JobManager  # noqa: E402
from models import list_checkpoints  # noqa: E402
from engine import cloud  # noqa: E402
from engine.cloud import api_key as h3_key  # noqa: E402


# Long enough for the page's own start-up questions to get the disk first. Warming torch straight
# away made the first load slower than it needed to be: reading a few hundred model filenames off a
# spinning disk and loading torch's DLLs off the same one are not friends.
WARM_AFTER = 20.0


def warm() -> None:
    """Pull torch in while the server is already answering.

    post.py leaves torch until something actually needs a tensor (see post._LazyTorch), which is
    what lets the port bind in seconds instead of minutes. That only moves the cost, so it is spent
    here, on a background thread, against the odds that you enhance something before it lands.
    Failures are silent: this is a head start, not a requirement.
    """
    try:
        import torch        # noqa: F401
    except Exception:
        pass


INPUTS = HERE / "inputs"
# Hints the preview can compute. "tile" is deliberately absent: its hint is the frame.
HINT_KINDS = {"depth", "softedge", "hed", "canny", "lineart", "scribble", "openpose"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".gif"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}          # Image -> Video's picture
# A gif is a video here -- dropped on Source it is a clip, and it is listed above as one -- but it
# is also a picture, and the panel is full of slots that take a picture: a style ref, a colour ref,
# a layer. Those are shown with an <img>, and a browser draws a gif in one perfectly well (it even
# plays, which for a style ref made from a run is no bad thing), and PIL reads its first frame
# where the engine wants pixels. So the slots may hold one; only the serving needed to know.
PICTURE_EXTS = IMAGE_EXTS | {".gif"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"}   # a beat for a pulse layer
jobs = JobManager()


def config() -> dict:
    """Machine-specific settings (config.json, not committed)."""
    f = HERE / "config.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}


def settings() -> dict:
    """presets.json with model file names resolved against config.json's models_root."""
    d = json.loads((HERE / "presets.json").read_text(encoding="utf-8"))
    root = (config().get("models_root") or str(HERE / "models")).rstrip("/\\")
    d["models_root"] = root
    d["checkpoint_dir"] = f"{root}/checkpoints"
    d["upscale_dir"] = f"{root}/upscale_models"
    for mode in d.get("modes", {}).values():
        sr = mode.get("style_ref")
        for c in [sr, sr["encoder"]] if sr else []:   # IP-Adapter + its image encoder: missing ones download on first use
            paths = [str(HERE / "models" / c["dir"] / n) for n in c["file"]] + [f"{root}/{c['dir']}/{n}" for n in c["file"]]
            c["path"] = next((q for q in paths if os.path.isfile(q)), str(HERE / "models" / c["dir"] / c.get("save_as", c["file"][0])))
            c["have"] = os.path.isfile(c["path"])
        refine_cn = [mode["refine"]["controlnet"]] if mode.get("refine", {}).get("controlnet") else []
        illusion = [mode["illusion"]] if mode.get("illusion") else []   # QR Code Monster, for the Shape card
        for c in list(mode.get("controlnets", {}).values()) + refine_cn + illusion:
            names = c["file"] if isinstance(c["file"], list) else [c["file"]]
            # DWARP's own models/controlnet first (e.g. the SD 2.1 nets), then the models folder's
            paths = [str(HERE / "models" / "controlnet" / n) for n in names] + [f"{root}/controlnet/{n}" for n in names]
            c["path"] = next((q for q in paths if os.path.isfile(q)), paths[0])   # missing: DWARP's folder
            c["have"] = os.path.isfile(c["path"])
            c["fetch"] = 0 if c["have"] else downloads.size(c["path"])   # downloads on first use: this many bytes
    d["fetchable"] = {name: k[2] for name, k in downloads.KNOWN.items()}   # checkpoints etc. the panel can promise
    return d


def run_or_404(run_id: str) -> Path:
    try:
        return runs.run_dir(run_id)
    except runs.RunNotFound:
        raise HTTPException(404, detail="Unknown run")


# ------------------------------------------------------------------ video helpers
def probe(path: str) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
                          "-show_entries", "stream=width,height,r_frame_rate,nb_read_packets,codec_name:format=duration",
                          "-of", "json", path], capture_output=True, text=True)
    if out.returncode != 0:
        raise ValueError(out.stderr.strip()[:300] or "ffprobe failed")
    data = json.loads(out.stdout)
    st = (data.get("streams") or [{}])[0]
    num, _, den = (st.get("r_frame_rate") or "24/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 24.0
    duration = float((data.get("format") or {}).get("duration") or 0)
    frames = int(st.get("nb_read_packets") or round(duration * fps))
    if not duration or fps > 240:          # e.g. a browser-recorded WebM: no duration, "1000 fps" = its clock
        fps, duration = _measured_rate(path, frames) or (fps, duration)
    return {"width": int(st["width"]), "height": int(st["height"]), "fps": fps, "frames": frames,
            "duration": duration, "codec": st.get("codec_name", ""),
            "audio": runs.has_audio(path)}      # is there a beat in here to drive a pulse layer


def _measured_rate(path: str, frames: int) -> tuple[float, float] | None:
    """fps and duration from the frames' own timestamps, for files whose header doesn't say."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
                          "-of", "csv=p=0", path], capture_output=True, text=True)
    times = sorted(float(t) for t in (line.strip().rstrip(",") for line in out.stdout.splitlines())
                   if t and t != "N/A")
    if len(times) < 2 or times[-1] <= times[0]:
        return None
    fps = round((len(times) - 1) / (times[-1] - times[0]), 3)
    return fps, round(max(frames, len(times)) / fps, 3)


def fit(width: int, height: int, max_size: int) -> tuple[int, int]:
    """Longest side -> max_size, aspect kept, both multiples of 8."""
    scale = max_size / max(width, height)
    return max(8, round(width * scale / 8) * 8), max(8, round(height * scale / 8) * 8)


def build_app() -> FastAPI:
    runs.RENDERS.mkdir(exist_ok=True)
    runs.empty_trash()          # anything a purge left behind last time goes now, not while you wait
    runs.tidy_work()            # and frames unpacked last time, which are a cache of the files beside them
    INPUTS.mkdir(exist_ok=True)
    app = FastAPI(title="DWARP")

    # -------------------------------------------------------------- page
    @app.get("/")
    def index():
        return FileResponse(HERE / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/fonts/{name}")
    def font(name: str):
        """The wordmark's font, bundled so the page works offline (vendor/fonts, OFL)."""
        f = HERE / "vendor" / "fonts" / Path(name).name
        if f.suffix != ".woff2" or not f.is_file():
            raise HTTPException(404, detail="No such font")
        return FileResponse(f, media_type="font/woff2", headers={"Cache-Control": "max-age=86400"})

    @app.get("/vendor/{name}")
    def vendor_js(name: str):
        """Bundled page scripts (anime.js, MIT), so the page works offline."""
        f = HERE / "vendor" / Path(name).name
        if f.suffix != ".js" or not f.is_file():
            raise HTTPException(404, detail="No such script")
        return FileResponse(f, media_type="text/javascript", headers={"Cache-Control": "max-age=86400"})

    @app.get("/js/{name}")
    def own_js(name: str):
        """The page's own scripts (web/), which index.html is too long to hold as well. The paint
        engine is one file of WebGL and it belongs in a file, not in another ten thousand lines."""
        f = HERE / "web" / Path(name).name
        if f.suffix != ".js" or not f.is_file():
            raise HTTPException(404, detail="No such script")
        return FileResponse(f, media_type="text/javascript", headers={"Cache-Control": "no-store"})

    @app.get("/vendor/mediapipe/{name:path}")
    def vendor_mediapipe(name: str):
        """MediaPipe Tasks Vision, bundled by install.bat so Motion Capture works offline.

        Its own folder rather than the flat /vendor route above: this one is a tree (wasm/ under
        it), and it serves three kinds of file the page route would refuse -- the ES module, the
        WebAssembly, and the .task model. Apache-2.0; LICENSE and NOTICE come down with it.
        """
        root = (HERE / "vendor" / "mediapipe").resolve()
        f = (root / name).resolve()
        if not str(f).startswith(str(root)) or not f.is_file():   # no climbing out of the folder
            raise HTTPException(404, detail="No such file")
        kind = {".mjs": "text/javascript", ".js": "text/javascript", ".wasm": "application/wasm",
                ".task": "application/octet-stream", ".txt": "text/plain"}.get(f.suffix)
        if not kind:
            raise HTTPException(404, detail="No such file")
        return FileResponse(f, media_type=kind,
                            headers={"Cache-Control": "public, max-age=31536000, immutable"})

    @app.post("/api/mocap/track")
    async def mocap_track(request: Request, path: str):
        """The landmarks of a take, written beside it as <take>.pose.json.

        Kept as data rather than only as the marker video, because the data is the half that can be
        redrawn at another size, retimed, or handed to something that is not a ControlNet at all.
        """
        clip = Path(path)
        if clip.parent.resolve() != INPUTS.resolve() or not clip.is_file():
            raise HTTPException(400, detail="Not a take in inputs/")
        body = await request.json()
        frames = body.get("frames") or []
        if not isinstance(frames, list):
            raise HTTPException(422, detail="frames must be a list")
        dest = clip.with_suffix(clip.suffix + ".pose.json")
        dest.write_text(json.dumps({"source": clip.name, "points": "coco18",
                                    "secs": body.get("secs"), "width": body.get("width"),
                                    "height": body.get("height"), "frames": frames}), encoding="utf-8")
        return {"path": str(dest), "frames": len(frames)}

    @app.get("/api/mocap/track")
    def mocap_track_read(path: str):
        """A take's landmarks back again, for drawing the markers or editing the performance."""
        clip = Path(path)
        track = clip.with_suffix(clip.suffix + ".pose.json")
        if clip.parent.resolve() != INPUTS.resolve() or not track.is_file():
            raise HTTPException(404, detail="That take has no pose track")
        return JSONResponse(json.loads(track.read_text(encoding="utf-8")))

    @app.get("/api/mediapipe")
    def mediapipe_ready():
        """Whether the bundle is on disk, so the panel can say so instead of failing at import.
        `has` says which of the optional models install.bat has fetched: the panel offers hands and
        a face only when their model is here, rather than failing when the switch is pressed."""
        root = HERE / "vendor" / "mediapipe"
        need = ["vision_bundle.mjs", "wasm/vision_wasm_internal.js", "wasm/vision_wasm_internal.wasm",
                "pose_landmarker_full.task"]
        missing = [n for n in need if not (root / n).is_file()]
        has = {"hand": (root / "hand_landmarker.task").is_file(),
               "face": (root / "face_landmarker.task").is_file()}
        return {"ready": not missing, "missing": missing, "has": has}

    @app.get("/presets.json")
    def presets():
        return JSONResponse(settings(), headers={"Cache-Control": "no-store"})

    @app.get("/api/info")
    def info():
        return {"output_dir": str(runs.RENDERS), "batch_name": "warpbox", "engine": "dwarp"}

    @app.get("/api/fs/exists")
    def exists(path: str = ""):
        p = Path(path.strip().strip('"')) if path.strip() else None
        return {"path": path, "checked": bool(p), "exists": bool(p and p.exists())}

    def embedding_dirs() -> list[str]:
        """Textual-inversion embeddings: the folder Settings names, else DWARP's own models/embeddings
        (a hand-picked set — a shared ComfyUI folder holds a lot)."""
        return [config().get("embeddings_dir") or str(HERE / "models" / "embeddings")]

    def lora_dirs() -> list[Path]:
        """LoRAs: the folder Settings names, else DWARP's own models/loras."""
        return [Path(config().get("loras_dir") or HERE / "models" / "loras")]

    # -------------------------------------------------------------- settings (config.json, re-read per request)
    @app.get("/api/comfy/workflows")
    def comfy_workflows():
        """The Comfy Cloud graphs this install has, and what each one takes. The panel builds itself from
        this — no references slot in a manifest means no References card — so dropping a graph into
        engine/comfy/ and naming it in workflows.json is the whole job of adding one."""
        try:
            # "hidden" parks a graph without deleting it: out of the picker, still in the
            # manifest and still renderable by id, so a direct submit can keep testing it.
            return {"workflows": [cloud.caps(w) for w in cloud.workflows("render")
                                  if not w.get("hidden")]}
        except cloud.CloudError as e:
            return {"workflows": [], "error": str(e)}

    @app.get("/api/comfy/briefs")
    def comfy_briefs():
        """The starting points a brief can be built from, and the ways a slot can bind, as plain
        labels. The panel draws its form from this: the retention words H3 actually reads stay in
        engine/comfy/briefs.json and never reach the page."""
        from engine import brief as brieflib
        return brieflib.catalogue()

    @app.post("/api/comfy/brief")
    async def comfy_brief(request: Request):
        """Compose the brief for a job, from the form as it stands. Pure text work, so the page can
        ask on every change and show you exactly what will go up before anything is spent."""
        from engine import brief as brieflib
        body = await request.json()
        return {"text": brieflib.compose(body if isinstance(body, dict) else {})}

    @app.get("/api/config")
    def get_config(count: bool = False):
        """`count` walks the checkpoints folder to total them. Settings asks for that; start-up does
        not, and it used to pay for the walk anyway on a call it makes before the page can paint."""
        c, root = config(), settings()["models_root"]
        return {"models_root": root, "own_models": (HERE / "models").as_posix(),
                "embeddings_dir": c.get("embeddings_dir", ""), "loras_dir": c.get("loras_dir", ""),
                "checkpoints": len(list_checkpoints(f"{root}/checkpoints")) if count else None,
                "root_ok": os.path.isdir(root),
                # H3 renders on Comfy Cloud. Whether a key is set, never the key: it is a live
                # credential, so it goes into config.json (gitignored) and is never read back out.
                "comfy_key": bool(h3_key(c)), "comfy_key_env": bool(h3_key({}))}

    @app.post("/api/config")
    async def set_config(request: Request):
        body = await request.json()
        c = config()
        if "models_root" in body:
            root = str(body["models_root"]).strip().strip('"').replace("\\", "/").rstrip("/")
            if not root or not os.path.isdir(root):
                raise HTTPException(422, detail=[{"message": f"No folder at {root!r}"}])
            c["models_root"] = root
        for k in ("embeddings_dir", "loras_dir"):   # blank = DWARP's own folder
            if k in body:
                d = str(body[k]).strip().strip('"').replace("\\", "/").rstrip("/")
                if d and not os.path.isdir(d):
                    raise HTTPException(422, detail=[{"message": f"No folder at {d!r}"}])
                c[k] = d
        if "comfy_api_key" in body:                 # blank clears it
            key = str(body["comfy_api_key"]).strip().strip('"')
            if key:
                c["comfy_api_key"] = key
            else:
                c.pop("comfy_api_key", None)
        for k in ("extra_embeddings", "extra_loras"):   # the old "also use the models folder's" switches
            c.pop(k, None)
        (HERE / "config.json").write_text(json.dumps(c, indent=2), encoding="utf-8")
        return get_config()

    @app.post("/api/open-models")
    def open_models(which: str = "own"):
        """Opens a Settings folder in Explorer: own (DWARP's models), root, embeddings or loras."""
        folder = {"root": settings()["models_root"], "embeddings": embedding_dirs()[0],
                  "loras": str(lora_dirs()[0]), "renders": str(runs.RENDERS)}.get(which, str(HERE / "models"))
        if which == "own":
            (HERE / "models").mkdir(exist_ok=True)
        if not os.path.isdir(folder):
            raise HTTPException(404, detail=f"No folder at {folder}")
        os.startfile(folder)  # Windows-only; this is a local tool
        return {"ok": True}

    @app.get("/api/loras")
    def loras():
        """LoRAs from DWARP's own models/loras (a hand-picked set), each with the family it was trained for;
        ones for other model types (Flux, video…) are left out."""
        seen, out = set(), []
        for folder in lora_dirs():
            for f in modelscan.lora_files(folder):
                if f.stem not in seen and (fam := modelscan.lora_family(f)):
                    seen.add(f.stem)
                    out.append({"name": f.stem, "path": f.as_posix(), "family": fam})
        return {"loras": sorted(out, key=lambda e: e["name"].lower())}

    @app.get("/api/embeddings")
    def embeddings():
        """Embeddings by name (what a prompt types), with the model family they were trained for.

        One trained here also carries what it was trained AS, read back from its log: a style word
        and a subject word are the same shape on disk, and training a style with the subject
        templates is the most common way a word comes out useless. The panel shows it beside the
        trigger, so the mismatch is visible before Retrain rather than afterwards in a log.
        """
        from engine.train_ti import summary

        out = []
        for name, f in modelscan.embedding_files(embedding_dirs()).items():
            if not (fam := modelscan.embedding_family(f)):
                continue
            e = {"name": name, "family": fam}
            log = f.with_name(f"{name}.log")
            if log.is_file() and (s := summary(log)):
                e["trained"] = s
            out.append(e)
        return {"embeddings": sorted(out, key=lambda e: e["name"].lower())}

    @app.post("/api/train/captions")
    async def read_captions(request: Request):
        """What each of these pictures is captioned, for the training panel.

        The caption lives in <picture>.txt beside the picture, which is where AUTOMATIC1111 keeps
        it -- so a set captioned anywhere else is already captioned for this, and one captioned
        here can be trained anywhere else.
        """
        from engine.train_ti import caption_of

        paths = [str(x) for x in ((await request.json()).get("paths") or [])][:400]
        return {"captions": {p: c for p in paths if (c := caption_of(p))}}

    @app.post("/api/train/caption")
    async def write_caption(request: Request):
        """Caption these pictures, or clear them with an empty text.

        Only ever writes a .txt next to a picture that is really there: the page sends paths, and a
        path from a page is not a reason to write anywhere on the disk.
        """
        body = await request.json()
        text = " ".join(str(body.get("text") or "").split())[:300]
        paths = [Path(str(x)) for x in (body.get("paths") or [])][:400]
        done = []
        for f in paths:
            if not f.is_file() or f.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"):
                continue
            txt = f.with_suffix(".txt")
            try:
                if text:
                    txt.write_text(text, encoding="utf-8")
                elif txt.is_file():
                    txt.unlink()
                done.append(str(f))
            except OSError as exc:
                raise HTTPException(500, detail=[{"message": f"could not write {txt.name}: {exc}"}]) from None
        return {"captioned": done, "text": text}

    @app.post("/api/embeddings/delete")
    async def delete_embedding(request: Request):
        """Delete every file a trigger word answers to: the final one, every step of it, its log.

        The picker keys on the file name, so `darkdream`, `darkdream-250` and `darkdream-3000` are
        one word as far as a prompt is concerned. Deleting one of them and leaving the rest is how
        you end up with a word that still fires and no longer means what you think.
        """
        import re as _re

        name = str((await request.json()).get("name") or "")
        if not _re.fullmatch(r"[A-Za-z][\w-]{1,62}", name):
            raise HTTPException(422, detail=[{"message": "that is not a trigger word"}])
        gone = []
        for d in embedding_dirs():
            folder = Path(d)
            if not folder.is_dir():
                continue
            for f in folder.iterdir():
                if not f.is_file():
                    continue
                stem, suffix = f.stem, f.suffix.lower()
                if stem != name and not _re.fullmatch(_re.escape(name) + r"-\d+", stem):
                    continue
                if suffix not in (".safetensors", ".pt", ".bin", ".log"):
                    continue
                try:
                    f.unlink()
                    gone.append(f.name)
                except OSError as exc:
                    raise HTTPException(500, detail=[{"message": f"could not delete {f.name}: {exc}"}]) from None
        if not gone:
            raise HTTPException(404, detail=[{"message": f"nothing called {name} in the embeddings folder"}])
        return {"deleted": sorted(gone)}

    _sys = {"t": 0.0, "v": None}

    @app.get("/api/system")
    def system():
        """The header's GPU meter: VRAM, load, temperature, power (nvidia-smi), plus CPU and RAM. Cached a second."""
        import time as _t
        if _t.time() - _sys["t"] < 1.0 and _sys["v"]:
            return _sys["v"]
        out = {"gpu": None}
        try:
            r = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu,"
                                "power.draw,power.limit,power.default_limit", "--format=csv,noheader,nounits"],
                               capture_output=True, text=True, timeout=3)
            f = [x.strip() for x in r.stdout.splitlines()[0].split(",")]
            num = lambda x: float(x) if x.replace(".", "", 1).isdigit() else None
            out["gpu"] = {"name": f[0], "vram_used": num(f[1]), "vram_total": num(f[2]), "load": num(f[3]),
                          "temp": num(f[4]), "power": num(f[5]), "power_limit": num(f[6]), "power_default": num(f[7])}
        except (OSError, IndexError, subprocess.SubprocessError):
            pass
        try:
            import psutil
            vm = psutil.virtual_memory()
            out["cpu"] = psutil.cpu_percent(interval=None)
            out["ram_used"], out["ram_total"] = vm.used / 2 ** 30, vm.total / 2 ** 30
        except Exception:
            pass
        _sys.update(t=_t.time(), v=out)
        return out

    @app.get("/api/motion")
    def motion():
        """Motion (AnimateDiff): motion modules and motion LoRAs, the models folder's (ComfyUI layout) and DWARP's own."""
        root = Path(settings()["models_root"])
        exts = (".safetensors", ".ckpt", ".pth")

        def scan(*dirs):
            found = {}
            for d in dirs:
                if d.is_dir():
                    for f in sorted(d.iterdir()):
                        if f.suffix.lower() in exts and f.name not in found:
                            found[f.name] = {"name": f.stem, "path": f.as_posix()}
            return list(found.values())
        # SD 1.5 motion modules only: not SDXL ones, the v3 adapter (a LoRA) or SparseCtrl. The page picks from
        # these by name (TemporalDiff, v2, AnimateLCM); AnimateLCM also needs its spatial LoRA.
        skip = re.compile(r"sdxl|adapter|sparsectrl", re.I)
        modules = [m for m in scan(HERE / "models" / "animatediff", root / "animatediff_models")
                   if not skip.search(m["name"])]
        for m in modules:
            m["fetch"] = 0
        have = {Path(m["path"]).name for m in modules}
        for name in ("temporaldiff-v1-animatediff.safetensors", "mm_sd_v15_v2.ckpt", "AnimateLCM_sd15_t2v.ckpt"):
            if name not in have:                  # not on disk: listed anyway, downloads on first use
                modules.append({"name": Path(name).stem, "path": (HERE / "models" / "animatediff" / name).as_posix(),
                                "fetch": downloads.size(name)})
        lcm = modelscan.animatelcm_lora(str(root / "animatediff_models" / "x"))
        return {"modules": modules,
                "loras": scan(HERE / "models" / "animatediff_motion_lora", root / "animatediff_motion_lora"),
                "lcm_lora": lcm or str(HERE / "models" / "loras" / "AnimateLCM_sd15_t2v_lora.safetensors"),
                "lcm_lora_fetch": 0 if lcm else downloads.size("AnimateLCM_sd15_t2v_lora.safetensors")}

    @app.get("/api/checkpoints")
    def checkpoints():
        root = settings().get("checkpoint_dir", "")
        return {"root": root, "checkpoints": list_checkpoints(root)}

    # -------------------------------------------------------------- input video
    @app.post("/api/upload")
    async def upload(request: Request, filename: str = "clip.mp4"):
        suffix = Path(filename).suffix.lower()
        if suffix not in VIDEO_EXTS | IMAGE_EXTS | AUDIO_EXTS:
            raise HTTPException(422, detail=f"Not a video, image or audio file: {filename}")
        stem = re.sub(r"[^\w\-]+", "_", Path(filename).stem)[:60] or "clip"
        target = INPUTS / f"{stem}-{uuid.uuid4().hex[:6]}{suffix}"
        size = 0
        with open(target, "wb") as fh:
            async for chunk in request.stream():
                fh.write(chunk)
                size += len(chunk)
        if size == 0:
            target.unlink(missing_ok=True)
            raise HTTPException(422, detail="Empty upload")
        if suffix in AUDIO_EXTS:                 # a beat: there is nothing to look at, only to read
            return {"path": str(target), "name": filename, "bytes": size, "audio": True}
        # A DWARP render carries the panel that made it (stamp.py). Said here rather than found
        # later: whatever the file was dropped on, the page can mention that the settings are in it.
        made_by = stamp.read(target)
        extra = {"settings": made_by} if made_by else {}
        if suffix in IMAGE_EXTS:                 # a picture: its size sets Image -> Video's aspect
            from PIL import Image
            try:
                with Image.open(target) as im:
                    w, h = im.size
            except Exception:
                target.unlink(missing_ok=True)
                raise HTTPException(422, detail=f"Could not read that image: {filename}")
            return {"path": str(target), "name": filename, "bytes": size, "image": True, "width": w, "height": h, **extra}
        return {"path": str(target), "name": filename, "bytes": size, **extra}

    @app.post("/api/settings/read")
    async def settings_read(request: Request, filename: str = "dropped"):
        """The settings inside a file dropped on the page, without keeping the file.

        A render dropped on the Source slot becomes a clip and lands in inputs/ like any upload.
        One dropped on the page is not being loaded at all -- it is being asked what made it -- so
        it is written to a scratch file, read, and deleted. ffprobe needs a path, and a 200 MB mp4
        is not worth holding in memory to avoid one.
        """
        suffix = Path(filename).suffix.lower()
        if suffix not in VIDEO_EXTS | IMAGE_EXTS:
            return {"settings": None}
        scratch = INPUTS / f".read-{uuid.uuid4().hex[:8]}{suffix}"
        try:
            with open(scratch, "wb") as fh:
                async for chunk in request.stream():
                    fh.write(chunk)
            return {"settings": stamp.read(scratch)}
        finally:
            scratch.unlink(missing_ok=True)

    @app.get("/api/settings/file")
    def settings_file(path: str):
        """The settings inside a file already on disk -- one picked rather than dropped."""
        return {"settings": stamp.read(path) if os.path.isfile(path) else None}

    # -------------------------------------------------------------- the Shape library (shapelib.py)
    @app.get("/api/shapes")
    def shapes_list():
        """Presets (drawn on first use: ready is false until they're on disk) and the user's own masks."""
        return shapelib.listing()

    @app.post("/api/shapes/draw")
    async def shapes_draw(request: Request):
        """One library preset at a speed and a density of your own. Named after what was asked for,
        so going back to a setting you liked is a stat() rather than a draw."""
        body = await request.json()
        try:
            return await asyncio.to_thread(shapelib.draw, str(body.get("preset") or ""),
                                           speed=body.get("speed"), density=body.get("density"))
        except (TypeError, ValueError, RuntimeError) as exc:
            raise HTTPException(422, detail=f"could not draw that shape: {exc}") from None

    @app.post("/api/shapes/upload")
    async def shapes_upload(request: Request, filename: str = "mask.png"):
        suffix = Path(filename).suffix.lower()
        if suffix not in VIDEO_EXTS | IMAGE_EXTS:
            raise HTTPException(422, detail=f"Not a video or image file: {filename}")
        shapelib.YOURS.mkdir(parents=True, exist_ok=True)
        stem = re.sub(r"[^\w\- ]+", "_", Path(filename).stem)[:60].strip() or "mask"
        target, n = shapelib.YOURS / f"{stem}{suffix}", 2
        while target.exists():                   # keep both: "name 2.png"
            target, n = shapelib.YOURS / f"{stem} {n}{suffix}", n + 1
        size = 0
        with open(target, "wb") as fh:
            async for chunk in request.stream():
                fh.write(chunk)
                size += len(chunk)
        if size == 0:
            target.unlink(missing_ok=True)
            raise HTTPException(422, detail="Empty upload")
        return {"path": str(target), "name": target.stem, "video": suffix in VIDEO_EXTS}

    @app.delete("/api/shapes")
    def shapes_delete(path: str):
        """Only the user's own masks (shapes/yours) can be deleted; presets come back anyway."""
        p = Path(path).resolve()
        if p.parent != shapelib.YOURS.resolve() or not p.is_file():
            raise HTTPException(404, detail="Not one of your shapes")
        p.unlink()
        return {"deleted": str(p)}

    @app.post("/api/shapes/open")
    def shapes_open():
        shapelib.YOURS.mkdir(parents=True, exist_ok=True)
        os.startfile(shapelib.YOURS)  # Windows-only; this is a local tool
        return {"ok": True}

    @app.get("/api/image/file")
    def image_file(path: str = ""):
        """A picture, for the panel and the stage: a style ref, a colour ref, Image -> Video's own.

        Takes a gif as well as a still. A gif reaches these slots the ordinary way -- it is an
        image/* file, so every picture slot accepts the drop, and /api/upload files it under its
        own name -- and then the card asked for it here and got a 404, which is a broken-picture
        icon sitting in the panel over a file that is perfectly fine.
        """
        if not path or not os.path.isfile(path) or Path(path).suffix.lower() not in PICTURE_EXTS:
            raise HTTPException(404, detail="No image at that path")
        return FileResponse(path)

    @app.get("/api/video/probe")
    def video_probe(path: str = "", max_size: int = 0, extract_nth_frame: int = 1):
        if not path or not os.path.isfile(path):
            raise HTTPException(404, detail=[{"message": "No video at that path"}])
        try:
            info = probe(path)
        except (ValueError, KeyError) as exc:
            raise HTTPException(422, detail=[{"message": f"Could not read that video: {exc}"}])
        w, h = fit(info["width"], info["height"], max_size) if max_size > 0 else (info["width"], info["height"])
        nth = max(1, extract_nth_frame)
        renderable = -(-info["frames"] // nth)
        return {"source": info, "render": {"width": w, "height": h}, "extract_nth_frame": nth,
                "renderable_frames": renderable, "max_frame": max(0, renderable - 1)}

    @app.get("/api/video/file")
    def video_file(path: str = ""):
        """The clip itself, for playing the source in clip view (range requests, so it can seek)."""
        if not path or not os.path.isfile(path) or Path(path).suffix.lower() not in VIDEO_EXTS:
            raise HTTPException(404, detail="No video at that path")
        return FileResponse(path)

    # A frame out of a clip, found by SEEKING to it rather than decoding everything in front of it.
    #
    # `select=eq(n,N)` reads the file from frame 0 and throws away all but one, so a scrub at the
    # right-hand end of a long clip decoded the whole thing -- and did it again for every position
    # the pointer passed through. On a 1446-frame 1080x1920 file that is most of a second per
    # frame, which is exactly the "not scrubbing well" of a transport that feels stuck.
    #
    # `-ss` BEFORE `-i` is an input seek: ffmpeg jumps to the keyframe before that time and decodes
    # forward from there, which is a handful of frames whatever the position. It needs a TIME, so
    # the file's frame rate has to be known -- read once per file and kept, since a clip's rate
    # does not change while it sits on disk. Without a rate (an odd container, a probe that failed)
    # it falls back to the old exact-but-slow select, which is still correct.
    _FPS: dict[str, tuple[float, float]] = {}        # path -> (fps, mtime it was read at)

    def clip_fps(path: str) -> float:
        try:
            stamp = os.path.getmtime(path)
        except OSError:
            return 0.0
        hit = _FPS.get(path)
        if hit and hit[1] == stamp:
            return hit[0]
        rate = runs.probe_field(path, "-select_streams", "v:0",
                                "-show_entries", "stream=r_frame_rate") or "0/0"
        num, _, den = rate.partition("/")
        try:
            fps = float(num) / float(den or 1)
        except (TypeError, ValueError, ZeroDivisionError):   # a rate we cannot read is not an error
            fps = 0.0
        _FPS[path] = (fps, stamp)
        return fps

    def one_frame(path: str, frame: int, vf: str, quality: int):
        frame = max(0, frame)
        fps = clip_fps(path)
        if fps > 0:
            # A hair before the frame, so rounding never lands on the one after it; -ss takes the
            # first frame at or after the time it is given.
            at = max(0.0, (frame - 0.25) / fps)
            cmd = ["ffmpeg", "-v", "error", "-ss", f"{at:.6f}", "-i", path, "-vf", vf]
        else:
            cmd = ["ffmpeg", "-v", "error", "-i", path, "-vf", f"select=eq(n\\,{frame})," + vf]
        return subprocess.run([*cmd, "-frames:v", "1", "-f", "image2pipe",
                               "-vcodec", "mjpeg", "-q:v", str(quality), "-"], capture_output=True)

    @app.get("/api/video/thumbnail")
    def video_thumbnail(path: str = "", frame: int = 0):
        if not path or not os.path.isfile(path):
            raise HTTPException(404, detail="No video at that path")
        out = one_frame(path, frame, "scale=480:480:force_original_aspect_ratio=decrease", 4)
        if out.returncode != 0 or not out.stdout:
            raise HTTPException(422, detail="Could not read that frame")
        return StreamingResponse(iter([out.stdout]), media_type="image/jpeg",
                                 headers={"Cache-Control": "max-age=3600"})

    @app.get("/api/diff/base")
    def diff_base(path: str = "", frame: int = 0, width: int = 512, height: int = 512, kind: str = "luma",
                  run: str = "", depth_model: str = "midas", fit: str = "stretch"):
        """One source frame, as the DepthDiff mask starts from it: the frame itself (luma) or its
        depth map. Either a clip frame at render size (path + frame + size; also the stage's clip
        view), or the frame a run started from (run + that run's frame number). JPEG like the
        engine's own source frames; depth as PNG. The page shapes it into the mask live."""
        if run:
            run_or_404(run)
            src = runs.layer_path(run, "init", frame)
            if not src:
                raise HTTPException(404, detail="No source frame for that run/frame")
            data = src.read_bytes()
        else:
            if not path or not os.path.isfile(path):
                raise HTTPException(404, detail="No video at that path")
            from engine.warp import scale_vf
            out = one_frame(path, frame, scale_vf(max(8, width), max(8, height), fit), 2)
            if out.returncode != 0 or not out.stdout:
                raise HTTPException(422, detail="Could not read that frame")
            data = out.stdout
        # luma is the frame itself, and so is tile -- that net has no preprocessor, the frame IS
        # its hint. Everything else is run through the same annotator the render uses, so what
        # the Guidance card shows is the hint rather than an impression of it.
        if kind not in HINT_KINDS:
            return StreamingResponse(iter([data]), media_type="image/jpeg", headers={"Cache-Control": "max-age=600"})
        import io
        import numpy as np
        from PIL import Image
        from engine.warp import control_hint
        buf = io.BytesIO()
        try:
            control_hint(np.asarray(Image.open(io.BytesIO(data)).convert("RGB")), kind,
                         depth_model).convert("RGB").save(buf, "PNG")
        except Exception as err:                 # a preview is never worth failing a panel over
            raise HTTPException(422, detail=f"Could not make a {kind} hint: {err}")
        return StreamingResponse(iter([buf.getvalue()]), media_type="image/png",
                                 headers={"Cache-Control": "max-age=600"})

    @app.post("/api/draw/record")
    async def draw_record(request: Request, speed: float = 4.0, fps: int = 24):
        """A drawing session, recorded in the browser as webm, written out as an mp4 to be used
        as a clip like any other footage. Sped up on the way, because the point of it is a
        timelapse: in real time most of the frames are a hand not moving."""
        raw = INPUTS / f"draw-session-{uuid.uuid4().hex[:6]}.webm"
        size = 0
        with open(raw, "wb") as fh:
            async for chunk in request.stream():
                fh.write(chunk)
                size += len(chunk)
        if size == 0:
            raw.unlink(missing_ok=True)
            raise HTTPException(422, detail="Nothing was recorded")
        speed = max(1.0, min(32.0, float(speed)))
        fps = max(1, min(60, int(fps)))
        out = raw.with_suffix(".mp4")
        # setpts BEFORE fps: the speed-up rewrites the timestamps and the fps filter then lays
        # them on an even grid. The other way round would resample first and stretch after, which
        # is how you get a clip whose frame count has nothing to do with its length.
        vf = (f"setpts=PTS/{speed:g}," if speed != 1 else "") + f"fps={fps}"
        done = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(raw), "-vf", vf, "-an",
                               "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
                               "-pix_fmt", "yuv420p", str(out)], capture_output=True)
        raw.unlink(missing_ok=True)
        if done.returncode != 0 or not out.is_file():
            out.unlink(missing_ok=True)
            detail = done.stderr.decode(errors="ignore").strip()[-200:] or "ffmpeg could not read it"
            raise HTTPException(422, detail=f"Could not write that recording: {detail}")
        return {"path": str(out), "name": out.name}

    # -------------------------------------------------------------- training a word
    @app.post("/api/train", status_code=202)
    async def train_embedding(request: Request):
        """Train one textual-inversion embedding from a handful of pictures.

        It goes through the same queue as a render -- one GPU, one job -- so the log, the progress
        and Cancel are the ones the page already knows how to show. What it writes lands in the
        embeddings folder under the trigger word, and the picker finds it on its next scan.
        """
        from engine import train_ti

        body = await request.json()
        job = dict(body.get("job") or {})
        job["out_dir"] = embedding_dirs()[0]       # Settings' folder, else DWARP's own
        tj = train_ti.TrainJob.from_dict(job)
        # One GPU, and a training holds it for a quarter of an hour, so a second one is never what
        # was meant: it is a double press, or a page that lost its stream and was pressed again.
        # Refused here rather than queued, because a queued training looks exactly like a dead one.
        busy = [j for j in jobs.list() if j["kind"] == "train" and j["state"] in ("queued", "running")]
        if busy:
            name = busy[0]["run_id"].replace("train-", "")
            raise HTTPException(409, detail=[{"message":
                f"{name} is already training \u2014 stop it first, or wait for it to finish"}])
        try:                                        # everything that can be known before a model loads
            train_ti.check(tj)
        except train_ti.TrainError as exc:
            raise HTTPException(422, detail=[{"message": str(exc)}]) from None
        return jobs.submit("train", f"train-{tj.token}", {"job": job, **train_ti.plan(tj)}).snapshot()

    # -------------------------------------------------------------- jobs
    @app.post("/api/jobs", status_code=202)
    async def submit(request: Request):
        body = await request.json()
        job, meta = body.get("job") or {}, body.get("meta") or {}
        job["embeddings_dir"] = embedding_dirs()   # names typed in a prompt load from here
        # Refine paints a run's own frames again, so its source is a folder inside .work -- which
        # is a cache of the run's file and may have been thinned since the panel was opened. Put
        # them back before the source is checked for, rather than failing on a path that is only
        # missing in the sense that nobody has asked for it lately.
        runs.unpack_at(job.get("video") or "")
        if job.get("lora") and not os.path.isfile(job["lora"]):
            raise HTTPException(422, detail=[{"message": f"LoRA not found: {job['lora']!r}"}])
        if job.get("family") in ("comfy", "h3"):
            # H3 renders on Comfy Cloud: no local checkpoint, and the clip is a reference (h3_video),
            # not the thing being repainted. Either a clip or a picture is enough.
            for key in ("h3_video", *[f"h3_refs[{i}]" for i in range(len(job.get("h3_refs") or []))]):
                path = job.get("h3_video") if key == "h3_video" else job["h3_refs"][int(key[8:-1])]
                if path and not os.path.isfile(path):
                    raise HTTPException(422, detail=[{"message": f"{'clip' if key == 'h3_video' else 'reference'} not found: {path!r}"}])
            if job.get("comfy_tracks") and not os.path.isfile(job["comfy_tracks"]):
                raise HTTPException(422, detail=[{"message": f"tracks not found: {job['comfy_tracks']!r}"}])
            if not job.get("h3_video") and not any(job.get("h3_refs") or []):   # "" is an empty slot
                raise HTTPException(422, detail=[{"message": "this workflow needs a clip, or a reference picture"}])
        else:
            for key in (("checkpoint",) + (("init_image",) if job.get("init_image") else ()) if job.get("t2v_frames")
                        else ("video", "checkpoint")):   # text / image -> video: no clip
                if not job.get(key) or not (os.path.isfile(job[key]) or key == "video" and os.path.isdir(job[key])
                                            or key == "checkpoint" and downloads.missing(job[key])):
                    raise HTTPException(422, detail=[{"message": f"{key} not found: {job.get(key)!r}"}])
        for key in ("motion", "motion_lora", "shape_qr_cn"):    # Motion's module / LoRA, QR Code Monster
            if job.get(key) and not os.path.isfile(job[key]) and not downloads.missing(job[key]):
                raise HTTPException(422, detail=[{"message": f"{key} not found: {job[key]!r}"}])
        if job.get("style_image") and not os.path.isfile(job["style_image"]):
            raise HTTPException(422, detail=[{"message": f"style image not found: {job['style_image']!r}"}])
        if job.get("shape") and not os.path.exists(job["shape"]):
            raise HTTPException(422, detail=[{"message": f"shape mask not found: {job['shape']!r}"}])
        for c in job.get("controlnets", []):
            if not os.path.isfile(c.get("path", "")) and not c.get("repo") and not downloads.missing(c.get("path", "")):   # downloads on first use
                raise HTTPException(422, detail=[{"message": f"ControlNet not found: {c.get('path')!r}"}])
        run_id, _ = runs.new_run()
        runs.write_meta(run_id, label=meta.get("label", ""), ui=meta.get("ui", {}), fps=meta.get("fps", 24))
        return jobs.submit("render", run_id, {"job": job, "fps": meta.get("fps", 24)}).snapshot()

    @app.get("/api/jobs")
    def list_jobs():
        return jobs.list()

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, detail="Unknown job")
        return job.snapshot()

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str):
        job = jobs.cancel(job_id)
        if not job:
            raise HTTPException(404, detail="Unknown job")
        return job.snapshot()

    @app.post("/api/jobs/{job_id}/prompts")
    async def job_prompts(job_id: str, request: Request):
        """Live prompt travel: the running render uses these from its next frame on."""
        body = await request.json()
        upd = {}
        if "prompt_keys" in body:
            upd["prompt_keys"] = body["prompt_keys"] or []
        if "prompt_blend" in body:
            upd["prompt_blend"] = int(body["prompt_blend"])
        if body.get("now"):                     # Live mode: a keyframe at the frame about to render
            upd["now"] = str(body["now"])
        # Live dials: Denoise, Frame Lock (as an absolute style_next) and Source mix, from the
        # next frame on. The engine re-derives what it caches off them.
        for k, lo, hi in (("style", 0.0, 1.0), ("style_next", -1.0, 1.0),
                          ("style_end", -1.0, 1.0), ("flow_blend", 0.0, 1.0)):
            if k in body:
                try:
                    upd[k] = min(hi, max(lo, float(body[k])))
                except (TypeError, ValueError):
                    pass
        # Live style ref: another picture for the IP-Adapter, and its two dials. The picture only --
        # the adapter this job loaded stays the adapter, so there is nothing to swap inside the UNet.
        if body.get("style_image"):
            p = str(body["style_image"])
            if not os.path.isfile(p):
                raise HTTPException(400, detail="No such style ref picture")
            upd["style_image"] = p
        if "style_scale" in body:
            try:
                upd["style_scale"] = min(2.0, max(0.0, float(body["style_scale"])))
            except (TypeError, ValueError):
                pass
        if "style_only" in body:
            upd["style_only"] = bool(body["style_only"])
        # Live image travel: a re-cut cue list, [[source frame, picture], ...]. A cue whose picture
        # is not there is dropped rather than failing the whole edit -- the render is mid-flight.
        # Live decks: the pair on the turntables, the fader, and where the button is taking it.
        if isinstance(body.get("style_decks"), list):
            # Two at most, and only ones that are really there. An empty list is a real edit: both
            # records off mid-render means both off, not "nothing changed".
            upd["style_decks"] = [str(q) for q in body["style_decks"][:2] if q and os.path.isfile(str(q))]
        if isinstance(body.get("style_gains"), list):      # a Strength per deck, in the same order
            gains = []
            for g in body["style_gains"][:2]:
                try:
                    gains.append(min(2.0, max(0.0, float(g))))
                except (TypeError, ValueError):
                    gains.append(0.0)
            upd["style_gains"] = gains
        for k, lo, hi in (("style_mix", 0.0, 1.0), ("style_mix_to", -1.0, 1.0)):
            if k in body:
                try:
                    upd[k] = min(hi, max(lo, float(body[k])))
                except (TypeError, ValueError):
                    pass
        if "style_blend" in body:                 # how many frames the crossfade button takes
            try:
                # 24 seconds at any sane rate: a sanity bound, not the panel's own ceiling
                upd["style_blend"] = max(0, min(1800, int(body["style_blend"])))
            except (TypeError, ValueError):
                pass
        if isinstance(body.get("layers"), list):   # Live layers: the stack, from the next frame on
            from engine import layers as layerlib
            upd["layers"] = layerlib.clean(body["layers"])
        if isinstance(body.get("camera"), dict):  # Live camera (Text / Image -> Video)
            cam = body["camera"]
            upd["camera"] = {k: (bool(v) if k == "cam_3d" else float(v)) for k, v in cam.items()
                             if k in ("cam_zoom", "cam_rotate", "cam_x", "cam_y", "cam_yaw", "cam_pitch", "cam_3d")}
        job = jobs.set_prompts(job_id, upd) if upd else jobs.get(job_id)
        if not job:
            raise HTTPException(404, detail="Unknown job")
        if isinstance(body.get("ui"), dict) and job.state not in TERMINAL:   # the run remembers its latest prompts
            ui = runs.read_meta(job.run_id).get("ui") or {}
            runs.write_meta(job.run_id, ui=ui | body["ui"])
        return job.snapshot()

    @app.post("/api/jobs/{job_id}/hint")
    async def job_hint(job_id: str, request: Request, kind: str = "pose", drawn: int = 1):
        """Live markers: one picture for one net of a running render, from its next frame on.

        A picture rather than a path, because this arrives several times a second while a render is
        going and the page has it as pixels already -- uploading it as a file first would be two
        round trips and a folder filling with skeletons. It lands on one file per net, overwritten,
        written beside itself and moved into place so the engine can never read half of one.
        """
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, detail="Unknown job")
        if job.state in TERMINAL:
            raise HTTPException(409, detail="That render has finished")
        kind = re.sub(r"[^a-z]", "", str(kind).lower())[:12]
        if kind not in ("pose", "depth", "edge", "softedge", "canny", "normal"):
            raise HTTPException(400, detail="Not a net this can steer")
        data = await request.body()
        if not data or len(data) > 8 * 1024 * 1024:
            raise HTTPException(400, detail="Empty, or far too big for one hint")
        dest = INPUTS / "live"
        dest.mkdir(parents=True, exist_ok=True)
        out = dest / f"{kind}.png"
        tmp = dest / f"{kind}.part.png"
        tmp.write_bytes(data)
        os.replace(tmp, out)
        # Merged with an edit not yet picked up, so pushing the pose does not drop a depth pushed
        # a moment ago: set_prompts merges by top-level key, and this is the key.
        held = (job.live_prompts or {}).get("live_hints") or {}
        jobs.set_prompts(job_id, {"live_hints": {**held, kind: {"path": str(out),
                                                                "drawn": bool(drawn)}}})
        return {"ok": True, "kind": kind, "bytes": len(data)}

    @app.get("/api/jobs/{job_id}/events")
    async def job_events(job_id: str):
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, detail="Unknown job")

        async def stream():
            revision = -1
            while True:
                snap = await asyncio.to_thread(jobs.wait_for_change, job, revision)
                if snap["revision"] != revision:
                    revision = snap["revision"]
                    yield f"data: {json.dumps(snap)}\n\n"
                else:
                    yield ": keepalive\n\n"
                if snap["state"] in TERMINAL:
                    break
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    # -------------------------------------------------------------- runs
    @app.get("/api/runs")
    def list_runs():
        return {"runs": runs.list_runs(), "root": str(runs.RENDERS)}

    # the Runs section: every run (hidden too), sizes, hide / show / delete from disk
    @app.get("/api/runs/catalog")
    def runs_catalog():
        return {"runs": runs.catalog(), "root": str(runs.RENDERS)}

    @app.get("/api/runs/sizes")
    def runs_sizes(recount: bool = False):
        return runs.sizes(recount)

    def _busy_runs() -> set[str]:
        return {j["run_id"] for j in jobs.list() if j["state"] not in TERMINAL}

    @app.post("/api/runs/visibility")
    async def runs_visibility(request: Request):
        body = await request.json()
        done = []
        for rid in body.get("ids", []):
            try:
                runs.hide(rid) if body.get("hidden") else runs.unhide(rid)
                done.append(rid)
            except runs.RunNotFound:
                pass
        return {"changed": done}

    @app.post("/api/runs/purge")
    async def runs_purge(request: Request):
        """Delete runs from disk for good (the Runs section asks first)."""
        ids, busy = (await request.json()).get("ids", []), _busy_runs()
        deleted, failed, freed = [], [], 0
        for rid in ids:
            if rid in busy:
                failed.append({"id": rid, "error": "still rendering"}); continue
            try:
                freed += runs.purge(rid); deleted.append(rid)
            except runs.RunNotFound:
                failed.append({"id": rid, "error": "not found"})
            except (PermissionError, OSError) as e:
                failed.append({"id": rid, "error": str(e)})
        return {"deleted": deleted, "failed": failed, "freed": freed}

    @app.get("/api/runs/{run_id}")
    def describe_run(run_id: str):
        run_or_404(run_id)
        # Opening a run is the moment its frames are wanted, so this is where a finished run is
        # unpacked from its own mp4. It costs a second the first time and nothing after that, and
        # it is why everything downstream -- scrubbing, Split, refine, enhance, re-assembly -- can
        # go on reading frames off disk without knowing a run is a single file now.
        runs.unpack(run_id)
        return runs.describe(run_id)

    @app.delete("/api/runs/{run_id}")
    def delete_run(run_id: str):
        run_or_404(run_id)
        if any(j["run_id"] == run_id and j["state"] not in TERMINAL for j in jobs.list()):
            raise HTTPException(409, detail="That run is still rendering — cancel it first")
        runs.hide(run_id)                   # off the list; the files stay on disk
        return {"removed": run_id}

    @app.get("/api/runs/{run_id}/image")
    def run_image(run_id: str, layer: str, frame: int):
        run_or_404(run_id)
        path = runs.layer_path(run_id, layer, frame)
        if not path:
            raise HTTPException(404, detail="No image for that layer/frame")
        return FileResponse(path)

    @app.get("/api/runs/{run_id}/thumbnail")
    def run_thumbnail(run_id: str, layer: str, frame: int):
        run_or_404(run_id)
        path = runs.thumbnail(run_id, layer, frame)
        if not path:
            raise HTTPException(404, detail="No image for that layer/frame")
        # The URL carries the time the frame was written, so a thumbnail at a given URL is that
        # picture forever: the browser may keep it and never ask again. An hour was the old answer,
        # which meant every boot after lunch fetched the whole strip over again.
        return FileResponse(path, headers={"Cache-Control": "public, max-age=31536000, immutable"})

    @app.get("/api/runs/{run_id}/video")
    def run_video(run_id: str):
        run_or_404(run_id)
        path = runs.video_path(run_id)
        if not path:
            raise HTTPException(404, detail="This run has no video yet")
        # Named, but inline: `filename=` on its own makes it an attachment, and the stage's own
        # <video> would download the clip instead of playing it. This way a Save As still gets the
        # run's name rather than the word "video".
        return FileResponse(path, media_type="video/mp4",
                            headers={"content-disposition": f'inline; filename="{path.name}"'})

    @app.get("/api/runs/{run_id}/gif")
    def run_gif(run_id: str, wide: int = 0):
        """The run as a looping gif, made from its mp4 (which must exist: the page builds it first).

        Built on the way out and kept in the run folder, so asking twice for the same run is a file
        read. A long render is a big gif and a slow one -- that is the nature of the format, and the
        page says the size when it lands rather than pretending otherwise.
        """
        run_or_404(run_id)
        if not runs.video_path(run_id):
            raise HTTPException(404, detail="This run has no mp4 yet to make a gif from")
        try:
            path = runs.gif_path(run_id, wide=wide or runs.GIF_WIDE)
        except (runs.RunNotFound, RuntimeError, OSError) as e:
            raise HTTPException(500, detail=str(e))
        return FileResponse(path, media_type="image/gif")

    @app.post("/api/runs/{run_id}/video", status_code=202)
    def make_video(run_id: str):
        run_or_404(run_id)
        if runs.is_legacy(run_id):
            raise HTTPException(422, detail="Old VibeWarp runs can't be re-assembled here")
        runs.unpack(run_id)
        if not runs.output_frames(run_id):
            raise HTTPException(422, detail="This run has no frames")
        return jobs.submit("video", run_id, {"fps": runs.fps(run_id)}).snapshot()

    @app.post("/api/runs/{run_id}/reverse")
    def reverse_run(run_id: str):
        """The run played backwards, as a run of its own. The one it came from is left alone."""
        run_or_404(run_id)
        try:
            return {"run": runs.reverse(run_id)}
        except ValueError as exc:
            raise HTTPException(422, detail=str(exc)) from None
        except (runs.RunNotFound, OSError, subprocess.CalledProcessError) as exc:
            raise HTTPException(422, detail=f"could not reverse that run: {exc}") from None

    @app.post("/api/runs/{run_id}/as_input")
    def run_as_input(run_id: str, frame: int | None = None):
        """A run fed back in (dragged from the stage onto the source slot): its mp4 as a new clip, or with
        `frame`, that output frame as a picture. Copied into inputs/, so it outlives the run."""
        import shutil
        run_or_404(run_id)
        seed = runs.summary(run_id).get("seed")
        stem = f"run{run_id}" + (f"_seed{seed}" if seed is not None else "")
        if frame is not None:
            runs.unpack(run_id)
            src = runs.output_frames(run_id).get(frame)
            if not src:
                raise HTTPException(404, detail=f"Run {run_id} has no frame {frame}")
            name = f"{stem}_{frame:06d}.png"
        else:
            src = runs.video_path(run_id)
            if not src:
                raise HTTPException(404, detail="This run has no video yet")
            name = f"{stem}.mp4"
        target = INPUTS / f"{Path(name).stem}-{uuid.uuid4().hex[:6]}{src.suffix}"
        shutil.copyfile(src, target)
        if frame is None:
            return {"path": str(target), "name": name}
        from PIL import Image
        with Image.open(target) as im:
            w, h = im.size
        return {"path": str(target), "name": name, "image": True, "width": w, "height": h}

    @app.put("/api/runs/{run_id}/label")
    async def set_label(run_id: str, request: Request):
        run_or_404(run_id)
        label = " ".join(str((await request.json()).get("label") or "").split())[:120]
        runs.write_meta(run_id, label=label)
        runs.rename_video(run_id)              # the file is named after the label; keep the two in step
        return {"id": run_id, "label": label}

    @app.get("/api/runs/{run_id}/job")
    def get_job_json(run_id: str):
        """What Refine starts from: size, prompt, seed and the frames on disk.

        Engine runs keep a job.json and it answers all of that. A cloud render doesn't write one -
        the frames are still there, so read their size off the first one and take the prompt and seed
        from the page state saved beside them. Refining a Comfy result through a local model is a
        real thing to want: the graph gave it the motion, diffusion gives it the look.
        """
        path = run_or_404(run_id)
        runs.unpack(run_id)                  # refine repaints the frames, so put them back
        frames = sorted((path / "frames").glob("*.png"))
        job = runs.read_job(run_id)
        if not job:
            if not frames:
                raise HTTPException(404, detail="This run has no frames")
            from PIL import Image
            with Image.open(frames[0]) as im:
                width, height = im.size
            ui = runs.read_meta(run_id).get("ui") or {}
            seed = ui.get("seed")
            job = {"engine": False, "width": width, "height": height, "hold": 1,
                   "prompt": ui.get("prompt") or "", "negative": ui.get("negative") or "",
                   "seed": int(seed) if isinstance(seed, (int, float)) else None}
        return {"engine": True} | job | {"frames_dir": str(path / "frames"), "frame_count": len(frames)}

    @app.get("/api/runs/{run_id}/ui")
    def get_ui(run_id: str):
        run_or_404(run_id)
        return runs.read_meta(run_id).get("ui") or {}

    @app.put("/api/runs/{run_id}/ui")
    async def put_ui(run_id: str, request: Request):
        run_or_404(run_id)
        runs.write_meta(run_id, ui=await request.json())
        return {"ok": True}

    @app.post("/api/runs/{run_id}/open")
    def open_run(run_id: str):
        own = runs.run_path(run_id)
        if own.is_file():                    # a run that is a file: shown in its day folder
            subprocess.run(["explorer", "/select,", str(own)], check=False)
        else:
            os.startfile(own)                # Windows-only; this is a local tool
        return {"ok": True}

    # -------------------------------------------------------------- post-process
    @app.get("/api/post/options")
    def post_options():
        """What Enhance can offer: the upscaling models on disk, and the cloud upscalers the manifest
        installs. Each cloud one carries its own controls, so the panel draws them from this and adding
        another upscaler stays a JSON entry plus a graph."""
        try:
            on_cloud = [cloud.upscale_caps(w) for w in cloud.workflows("upscale")]
        except cloud.CloudError:
            on_cloud = []
        return {"upscalers": post.list_upscalers(settings().get("upscale_dir", "")),
                "cloud": on_cloud, "cloud_key": bool(h3_key(config())),
                "rife": post.RIFE_WEIGHTS.is_file(), "film": post.FILM_WEIGHTS.is_file(), "active": post.active_job()}

    @app.post("/api/runs/{run_id}/post")
    async def post_run(run_id: str, request: Request):
        body = await request.json()
        path = run_or_404(run_id)
        if not body.get("cloud"):
            runs.unpack(run_id)              # an enhance on this card works from the frames
        # A cloud upscale holds nothing here, so it is allowed to run while a render has the card.
        if body.get("cloud"):
            wid = str(body["cloud"])
            if wid not in {w["id"] for w in cloud.workflows("upscale")}:
                raise HTTPException(422, detail=f"Unknown cloud upscaler {wid}")
            params = body.get("params")
            if params is not None and not isinstance(params, dict):
                raise HTTPException(422, detail="params must be an object")
            try:
                return post.start_cloud(path, wid, params or {})
            except (RuntimeError, cloud.CloudError) as exc:
                raise HTTPException(409, detail=str(exc))
        if jobs.busy():
            raise HTTPException(409, detail="Wait for the render to finish — both need the GPU")
        smooth, scale, name = int(body.get("smooth", 1)), int(body.get("scale", 2)), body.get("upscaler") or None
        if smooth not in (1, 2, 3, 4) or scale not in (2, 4):
            raise HTTPException(422, detail="smooth must be 1–4, scale 2 or 4")
        if smooth == 1 and not name:
            raise HTTPException(422, detail="Pick an upscaler or a smoothing factor")
        interp = body.get("interp") or "rife"
        if interp not in post.INTERPS:
            raise HTTPException(422, detail=f"Unknown interpolation {interp}")
        up_dir = settings().get("upscale_dir", "")
        up_path = None
        if name:
            if name not in post.list_upscalers(up_dir):
                raise HTTPException(422, detail=f"Unknown upscaler {name}")
            up_path = os.path.join(up_dir, name)
        try:
            return post.start(path, "warpbox", fps=runs.fps(run_id), smooth=smooth, upscaler_path=up_path, scale=scale,
                              slowmo=bool(body.get("slowmo")), interp=interp)
        except RuntimeError as exc:
            raise HTTPException(409, detail=str(exc))

    @app.post("/api/tracks")
    async def make_tracks(request: Request):
        """Track a video's motion into path data a motion-control model can follow. The clip can be
        anything on disk — your footage, or a warp render, which is the interesting one."""
        body = await request.json()
        src = body.get("path") or ""
        if not src or not os.path.isfile(src):
            raise HTTPException(422, detail=f"no video at {src!r}")
        if jobs.busy():
            raise HTTPException(409, detail="Wait for the render to finish — both need the GPU")
        try:
            return post.start_tracks(
                src, INPUTS / "tracks",
                points=max(1, min(128, int(body.get("points", 24)))),
                length=max(2, min(1024, int(body.get("length", 81)))),
                width=max(16, min(4096, int(body.get("width", 720)))),
                height=max(16, min(4096, int(body.get("height", 720)))),
                trim=body.get("trim") or None, fps=float(body.get("fps", 16)))
        except RuntimeError as exc:
            raise HTTPException(409, detail=str(exc)) from None

    @app.post("/api/tracks/refit")
    async def refit_tracks(request: Request):
        """The same measurement at a different Length, output box or path count. All of the cost of
        tracking is in the chase, which was saved beside the JSON, so this is arithmetic — no GPU, and
        it runs happily while a render has the card."""
        from engine import tracks as tk
        body = await request.json()
        folder = (INPUTS / "tracks").resolve()
        chase = Path(str(body.get("chase") or "")).resolve()
        if folder not in chase.parents or not chase.is_file():
            raise HTTPException(422, detail="no saved measurement to refit — measure it again")
        try:
            return tk.refit(
                chase,
                points=max(1, min(128, int(body.get("points", 24)))),
                length=max(2, min(1024, int(body.get("length", 81)))),
                width=max(16, min(4096, int(body.get("width", 720)))),
                height=max(16, min(4096, int(body.get("height", 720)))))
        except tk.TrackError as exc:
            raise HTTPException(422, detail=str(exc)) from None

    @app.get("/api/fields")
    def field_kinds():
        """The authored motion fields this install offers, with the dials each one reads. The panel
        builds its controls from this, so a new field is an entry in engine/fields.py and no page edit."""
        from engine import fields
        return {"kinds": fields.KINDS}

    @app.post("/api/fields")
    async def make_field(request: Request):
        """A motion field authored rather than measured off a clip — from a formula, or from the
        lines the user dragged on the preview, which arrive as `strokes`. Milliseconds of numpy,
        so unlike tracking it answers in the request instead of going on the queue, and it hands the
        points back with the file so the page can animate them without reading it again."""
        from engine import fields
        body = await request.json()
        try:
            return fields.make(
                INPUTS / "tracks", kind=str(body.get("kind") or "pan"),
                points=max(1, min(128, int(body.get("points", 24)))),
                length=max(2, min(1024, int(body.get("length", 81)))),
                width=max(16, min(4096, int(body.get("width", 720)))),
                height=max(16, min(4096, int(body.get("height", 720)))),
                amount=max(-1.0, min(1.0, float(body.get("amount", 0.45)))),
                angle=float(body.get("angle", 0)) % 360.0,
                seed=int(body.get("seed", 0)),
                strokes=body.get("strokes"))        # the Draw kind: lines dragged on the preview
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, detail=f"could not draw that field: {exc}") from None

    @app.get("/api/masks")
    def mask_patterns():
        """The colour masks this install can draw. The panel builds its picker from this list, so a
        new pattern is an entry in engine/masks.py and no page edit."""
        from engine import masks
        return {"patterns": masks.PATTERNS, "colours": masks.NAMES}

    @app.post("/api/layers/plate")
    async def layers_plate(request: Request):
        """The layer stack composited into one clip, so the stage can show what will actually be
        rendered rather than the clip that happens to be at the bottom of it.

        Named after what is in it (every path, mode, opacity, level and mtime), so the same stack is
        flattened once and moving a slider back finds the old plate still there.
        """
        from engine import layers as layerlib
        body = await request.json()
        stack = layerlib.clean(body.get("layers") or [])
        for L in stack:
            # A generated layer has no file to be missing: it is drawn into the flatten itself.
            # Noise and a pulse are both drawn, and asking after only one of them meant a stack
            # with a pulse at the bottom was refused as "no layer at " -- a 404 naming no file,
            # because there was no file to name. layers.generated() is the one that knows.
            if not layerlib.generated(L) and not os.path.isfile(L["path"]):
                raise HTTPException(404, detail=f"no layer at {L['path']}")
        if not layerlib.plan(stack):
            raise HTTPException(422, detail="a plate needs a layer that is not a matte")
        try:
            # In a thread: this is ffmpeg over a whole clip, and on the loop it would hold up every
            # other request -- including the frame thumbnails the page's own live preview runs on.
            return await asyncio.to_thread(
                layerlib.plate, INPUTS / "plates", stack,
                width=max(0, min(4096, int(body.get("width", 0)))),
                height=max(0, min(4096, int(body.get("height", 0)))),
                frames=max(0, min(4096, int(body.get("frames", 0)))),
                fps=max(0.0, min(120.0, float(body.get("fps", 0)))))
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(422, detail=f"could not flatten the layers: {exc}") from None

    @app.post("/api/layers/still")
    async def layers_still(request: Request):
        """The stack flattened to one picture, for Image -> Video: what the render starts from."""
        from engine import layers as layerlib
        body = await request.json()
        stack = body.get("layers") or []
        if not isinstance(stack, list) or not stack:
            raise HTTPException(422, detail="No layers to flatten")
        try:
            return await asyncio.to_thread(
                layerlib.plate_still, INPUTS / "plates", stack,
                width=max(0, min(4096, int(body.get("width", 0)))),
                height=max(0, min(4096, int(body.get("height", 0)))))
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(422, detail=f"could not flatten the layers: {exc}") from None

    @app.get("/api/noise/patterns")
    def noise_patterns():
        """The kinds of noise there are. Data, so the picker follows the engine."""
        from engine import noise
        return noise.catalogue()

    @app.get("/api/noise/preview")
    def noise_preview(kind: str = "static", width: int = 256, height: int = 144):
        """One kind as a small loop, for the picker: grain you cannot see before you pick it is a
        guess, and four kinds of grey rectangle all look alike until they move."""
        from engine import noise
        try:
            out = noise.preview(INPUTS / "noise" / "_preview", kind, width, height)
        except (TypeError, ValueError, RuntimeError) as exc:
            raise HTTPException(422, detail=f"could not draw that preview: {exc}") from None
        return FileResponse(out, media_type="video/mp4", headers={"Cache-Control": "max-age=3600"})

    @app.get("/api/pulse/patterns")
    def pulse_patterns():
        """The kinds of pulse layer there are. Data, so the picker follows the engine."""
        from engine import pulse
        return pulse.catalogue()

    @app.get("/api/pulse/preview")
    def pulse_preview(kind: str = "burst", width: int = 256, height: int = 144):
        """One pattern as a small loop at a steady count, for the picker."""
        from engine import pulse
        try:
            out = pulse.preview(INPUTS / "pulse" / "_preview", kind, width, height)
        except (TypeError, ValueError, RuntimeError) as exc:
            raise HTTPException(422, detail=f"could not draw that preview: {exc}") from None
        return FileResponse(out, media_type="video/mp4", headers={"Cache-Control": "max-age=3600"})

    @app.post("/api/pulse/envelope")
    async def pulse_envelope(request: Request):
        """The signal on its own, so the panel can draw what the layer is about to do."""
        from engine import pulse
        body = await request.json()
        try:
            return {"env": await asyncio.to_thread(
                pulse.envelope,
                max(1, min(4096, int(body.get("frames", 124)))),
                max(1.0, min(120.0, float(body.get("fps", 24)))),
                bpm=float(body.get("bpm", 120.0)), division=float(body.get("division", 1.0)),
                audio=str(body.get("audio") or ""), band=str(body.get("band") or "all"),
                start=float(body.get("start", 0.0)), gain=float(body.get("gain", 1.0)),
                attack=float(body.get("attack", 0.02)), release=float(body.get("release", 0.22)))}
        except (TypeError, ValueError, RuntimeError) as exc:
            raise HTTPException(422, detail=f"could not read that beat: {exc}") from None

    @app.post("/api/layers/beat")
    async def layers_beat(request: Request):
        """One number per frame, 0..1: the beat, and nothing else.

        The picture a pulse layer makes is drawn where it is composited -- in the page for the
        preview, in numpy for the render -- so none of the dials that move the picture come
        anywhere near the server. What cannot be worked out in the page is the beat itself when it
        comes from a track, because that is an audio analysis; a count could be, but then the page
        and the engine would each have their own idea of where the hits are, and a hit landing a
        frame apart from itself is the one disagreement that would actually show.
        """
        body = await request.json()
        from engine import pulse
        try:
            env = await asyncio.to_thread(
                pulse.envelope,
                max(1, min(8192, int(body.get("frames", 120)))),
                max(1.0, min(120.0, float(body.get("fps", 24)))),
                bpm=float(body.get("bpm", 120.0)), division=float(body.get("division", 1.0)),
                audio=str(body.get("audio") or ""), band=str(body.get("band") or "all"),
                start=float(body.get("start", 0.0)), gain=float(body.get("gain", 1.0)),
                drift=float(body.get("drift", 0.0)), seed=int(body.get("seed", 0)))
        except Exception as exc:
            import traceback
            traceback.print_exc()
            raise HTTPException(422, detail=f"could not read that beat: "
                                            f"{type(exc).__name__}: {exc}") from None
        return {"env": env, "frames": len(env)}

    @app.post("/api/layers/pulse")
    async def layers_pulse(request: Request):
        """A pulse layer, cut to the size and length of whatever it is going over. Named after what
        is in it, beat and all, so asking twice costs one stat()."""
        from engine import pulse
        body = await request.json()
        try:
            return await asyncio.to_thread(
                pulse.clip, INPUTS / "pulse", invert=bool(body.get("invert")),
                kind=str(body.get("kind") or "burst"),
                width=max(16, min(4096, int(body.get("width", 768)))),
                height=max(16, min(4096, int(body.get("height", 768)))),
                frames=max(2, min(4096, int(body.get("frames", 124)))),
                fps=max(1.0, min(120.0, float(body.get("fps", 24)))),
                amount=float(body.get("amount", 1.0)), seed=int(body.get("seed", 0)),
                bpm=float(body.get("bpm", 120.0)), division=float(body.get("division", 1.0)),
                audio=str(body.get("audio") or ""), band=str(body.get("band") or "all"),
                start=float(body.get("start", 0.0)), gain=float(body.get("gain", 1.0)),
                drift=float(body.get("drift", 0.0)),
                # Left out = that pattern's own default, which is not the same number for all of
                # them: pulse.dial decides, so this does not hold a second copy of it.
                scale=body.get("scale"), boil=body.get("boil"))
        except Exception as exc:
            # Everything, not the three it used to name: anything else came back as a bare 500
            # with "Internal Server Error" in it, which tells whoever is looking at the panel
            # nothing at all. The traceback still goes to the console for the real answer.
            import traceback
            traceback.print_exc()
            raise HTTPException(422, detail=f"could not make the pulse: "
                                            f"{type(exc).__name__}: {exc}") from None

    @app.get("/api/masks/preview")
    def mask_preview(pattern: str = "circle", width: int = 256, height: int = 144,
                     amount: float = 1.0):
        """One pattern as a small loop, for the picker. A mask you cannot see before you pick it is
        a guess, and the swatches never showed the shape. Drawn once, then read off disk."""
        from engine import masks
        try:
            out = masks.preview(INPUTS / "masks" / "_preview", pattern, width, height, amount)
        except (TypeError, ValueError, RuntimeError) as exc:
            raise HTTPException(422, detail=f"could not draw that preview: {exc}") from None
        return FileResponse(out, media_type="video/mp4", headers={"Cache-Control": "max-age=3600"})

    @app.post("/api/masks")
    async def make_mask(request: Request):
        """One colour mask, drawn at the size and length of the render it is for. Flat colour and
        PIL, so it answers in the request like a field does rather than going on the queue."""
        from engine import masks
        body = await request.json()
        try:
            return await asyncio.to_thread(
                masks.make, INPUTS / "masks", pattern=str(body.get("pattern") or "circle"),
                width=max(16, min(4096, int(body.get("width", 848)))),
                height=max(16, min(4096, int(body.get("height", 480)))),
                frames=max(2, min(1024, int(body.get("frames", 124)))),
                fps=max(1.0, min(120.0, float(body.get("fps", 24)))),
                amount=float(body.get("amount", 1.0)))
        except (TypeError, ValueError, RuntimeError) as exc:
            raise HTTPException(422, detail=f"could not draw that mask: {exc}") from None

    @app.get("/api/tracks/file")
    def tracks_file(path: str):
        """One tracks JSON, to show or to copy. Only out of the tracks folder: this reads a file by
        path, so it is pinned to the one directory DWARP writes them into."""
        folder = (INPUTS / "tracks").resolve()
        target = Path(path).resolve()
        if folder not in target.parents or target.suffix != ".json" or not target.is_file():
            raise HTTPException(404, detail="Not a tracks file")
        return FileResponse(target, media_type="application/json",
                            headers={"Cache-Control": "max-age=600"})

    @app.get("/api/post/{job_id}")
    def post_status(job_id: str):
        job = post.get_job(job_id)
        if not job:
            raise HTTPException(404, detail="Unknown post job")
        return job

    @app.post("/api/post/{job_id}/cancel")
    def post_cancel(job_id: str):
        job = post.cancel(job_id)
        if not job:
            raise HTTPException(404, detail="Unknown post job")
        return job

    def hidden_outputs(folder: Path) -> dict:
        """Enhanced mp4s taken off the list: {name: its mtime then}. The files stay; a newer file of the
        same name (enhanced again) shows up again."""
        try:
            return json.loads((folder / ".hidden").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    @app.get("/api/runs/{run_id}/outputs")
    def outputs(run_id: str):
        folder = run_or_404(run_id) / "post"
        if not folder.is_dir():
            return []
        hidden = hidden_outputs(folder)
        # Only what an enhance finished: a .part.mp4 is being written (or was left by one that
        # failed), and a .snd.mp4 is the sound being copied on by an older build of this.
        # A still is an output too: a one-frame run upscales to a picture rather than an mp4.
        files = [f for f in (*folder.glob("*.mp4"), *folder.glob("*.png"))
                 if not f.name.endswith((".part.mp4", ".snd.mp4", ".part.png"))
                 and hidden.get(f.name) != int(f.stat().st_mtime)]
        return [{"name": f.name, "bytes": f.stat().st_size, "modified": f.stat().st_mtime}
                for f in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)]

    @app.get("/api/runs/{run_id}/frames.zip")
    def frames_zip(run_id: str):
        """Every frame of a run as PNGs in a zip, written as it is sent.

        A run is one mp4 now, and the frames beside it are a cache of it -- so this unpacks first,
        the same way opening a run does, and the zip is built in memory a frame at a time rather
        than copied to a temp file first: a long run is hundreds of megabytes and none of it needs
        to be on disk twice."""
        import io, zipfile
        run_or_404(run_id)
        runs.unpack(run_id)
        frames = runs.output_frames(run_id)
        if not frames:
            raise HTTPException(404, detail="That run has no frames to download")
        stem = Path(runs.run_path(run_id)).stem

        def chunks():
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:   # PNGs: already compressed
                for n in sorted(frames):
                    zf.write(frames[n], f"{stem}/{n:06d}.png")
                    yield buf.getvalue()
                    buf.seek(0), buf.truncate(0)
            yield buf.getvalue()

        return StreamingResponse(chunks(), media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{stem}_frames.zip"'})

    @app.delete("/api/runs/{run_id}/post/{name}")
    def hide_output(run_id: str, name: str):
        """Take an enhanced output off the list — the file stays in the run's post folder."""
        if not re.fullmatch(r"[\w.\-]+\.(mp4|png)", name):
            raise HTTPException(400, detail="Bad file name")
        folder = run_or_404(run_id) / "post"
        path = folder / name
        if not path.is_file():
            raise HTTPException(404, detail="No such output")
        hidden = hidden_outputs(folder)
        hidden[name] = int(path.stat().st_mtime)
        (folder / ".hidden").write_text(json.dumps(hidden, indent=2), encoding="utf-8")
        return {"removed": name}

    @app.get("/api/runs/{run_id}/post/{name}")
    def output_file(run_id: str, name: str):
        if not re.fullmatch(r"[\w.\-]+\.(mp4|png)", name):
            raise HTTPException(400, detail="Bad file name")
        path = run_or_404(run_id) / "post" / name
        if not path.is_file():
            raise HTTPException(404, detail="No such output")
        return FileResponse(path, media_type="image/png" if path.suffix == ".png" else "video/mp4")

    return app


def main():
    parser = argparse.ArgumentParser(prog="dwarp")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8013)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    import uvicorn
    app = build_app()
    warming = Timer(WARM_AFTER, warm)            # torch loads once the page has had the disk
    warming.daemon = True                        # never hold up a ctrl-c on account of a head start
    warming.start()
    if not args.no_browser:
        Timer(1.2, lambda: webbrowser.open(f"http://{args.host}:{args.port}")).start()
    print(f"DWARP  →  http://{args.host}:{args.port}   (ctrl-c to stop)", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    sys.exit(main())
