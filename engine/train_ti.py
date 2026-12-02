"""Textual inversion: teach the model one new word from a handful of pictures.

Nothing in the model changes. A new token is added to CLIP's vocabulary and its rows in the
token-embedding table -- a few hundred KB, `vectors` x 768 numbers for SD 1.5 -- are the only
thing trained. Everything else (UNet, VAE, the rest of the text encoder) is frozen and never
sees a gradient step. That is why this fits on a 12 GB card and why the result is a *word*: once
it is in, the trigger is a token like any other, and it travels through prompts, keyframes, Looks
and the negative exactly as a real word does.

The file it writes is one tensor under `emb_params`, which is what AUTOMATIC1111 and Forge read
and also what diffusers' `load_textual_inversion` takes (a single-key file is read as the
embedding whatever the key is called). So a word trained here loads in DWARP's own Embedding
picker with no new code, and in a WebUI, from the same file.

The trigger word is the FILE NAME: modelscan.embedding_files() keys on the stem and
warp.load_embeddings() matches that stem as a whole word in the prompt.

SD 1.5 and SD 2.x only. SDXL has two text encoders and so needs two sets of vectors in one file;
warp.load_embeddings() refuses SDXL embeddings today, so training one would be a file nothing here
could use.
"""
from __future__ import annotations

import random
import re
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image

from engine import vram

# What the trigger is asked to complete. A style word has to survive being attached to anything,
# so it is trained against sentences that say nothing about the subject; a subject word is trained
# against sentences that say nothing about the style. Each is the other's negative space, and
# picking the wrong set is the most common way a textual inversion comes out useless -- a "style"
# trained on "a photo of a {}" learns the objects in your pictures instead of how they look.
STYLE_TEMPLATES = [
    "a painting in the style of {}", "a rendering in the style of {}", "a picture in the style of {}",
    "a drawing in the style of {}", "an illustration in the style of {}", "a photograph in the style of {}",
    "a cropped picture in the style of {}", "a close-up in the style of {}", "a bright picture in the style of {}",
    "a dark picture in the style of {}", "a weird picture in the style of {}", "a clean picture in the style of {}",
    "the style of {}", "art in the style of {}", "a work in the style of {}", "a frame in the style of {}",
]
# The same two sets for a captioned picture: the caption says what is in it, so the trigger is left
# with what the caption does not explain. This is the difference between a style word that means
# "this look" and one that also quietly means "a portrait, head-on, on a dark background".
STYLE_FILEWORDS = [
    "a painting of {w}, art by {t}", "a rendering of {w}, art by {t}", "a picture of {w}, art by {t}",
    "a drawing of {w}, in the style of {t}", "an illustration of {w}, in the style of {t}",
    "a cropped painting of {w}, art by {t}", "a close-up painting of {w}, art by {t}",
    "a dark picture of {w}, in the style of {t}", "a bright picture of {w}, in the style of {t}",
    "{w}, art by {t}", "{w}, in the style of {t}", "a work depicting {w}, art by {t}",
]
SUBJECT_FILEWORDS = [
    "a photo of a {t}, {w}", "a rendering of a {t}, {w}", "a cropped photo of the {t}, {w}",
    "a close-up photo of a {t}, {w}", "a dark photo of the {t}, {w}", "a bright photo of the {t}, {w}",
    "a photo of a {t} \u2014 {w}", "{t}, {w}", "a picture of the {t}, {w}",
]
SUBJECT_TEMPLATES = [
    "a photo of a {}", "a rendering of a {}", "a cropped photo of the {}", "the photo of a {}",
    "a photo of a clean {}", "a photo of a dirty {}", "a dark photo of the {}", "a photo of my {}",
    "a photo of the cool {}", "a close-up photo of a {}", "a bright photo of the {}", "a cropped photo of a {}",
    "a photo of the {}", "a good photo of the {}", "a photo of one {}", "a close-up photo of the {}",
    "a rendition of the {}", "a photo of the clean {}", "a rendition of a {}", "a photo of a nice {}",
    "a good photo of a {}", "a photo of the nice {}", "a photo of the small {}", "a photo of the weird {}",
    "a photo of the large {}", "a photo of a cool {}", "a photo of a small {}",
]

# How hard and how long, as two choices rather than five sliders. Both are the same recipe at a
# different length: the learning rate is the one number that must not be guessed at, so it is not
# on offer. A style needs more vectors than a subject -- it is describing a way of doing things
# rather than a thing -- and more vectors need more steps to settle.
PROFILES = {
    "style":   {"fast": dict(steps=1200, vectors=4), "quality": dict(steps=3000, vectors=8)},
    "subject": {"fast": dict(steps=1000, vectors=2), "quality": dict(steps=2500, vectors=4)},
}
LR = 5e-3                                   # A1111's default, and the one most guides are written for
WARMUP = 0.06                               # a short ramp: a cold start at 5e-3 can blow the vectors out
VALID = re.compile(r"^[A-Za-z][\w-]{1,62}$")   # the trigger is matched in a prompt as a whole word


class TrainError(RuntimeError):
    """Something the page should show as a sentence, not as a traceback."""


@dataclass
class TrainJob:
    images: list = field(default_factory=list)   # the dataset, as file paths
    token: str = ""                              # the trigger word, and the file's name
    checkpoint: str = ""                         # which model it is being trained for
    family: str = "sd15"                         # sd15 | sd2 (sdxl is refused)
    out_dir: str = ""                            # where embeddings live (Settings, or models/embeddings)
    kind: str = "style"                          # style | subject -- which templates
    speed: str = "quality"                       # quality | fast
    init_word: str = ""                          # what the vectors start as; blank = the kind's own default
    size: int = 512
    seed: int = 0
    flip: bool = True                            # left-right, for anything that is not lettering
    vram_ceiling: float = 0.0
    overwrite: bool = False

    @staticmethod
    def from_dict(d: dict) -> "TrainJob":
        known = {f for f in TrainJob.__dataclass_fields__}
        return TrainJob(**{k: v for k, v in d.items() if k in known})


def summary(logfile) -> dict | None:
    """What the files beside this log were last trained as, or None if nothing finished.

    The log is the only record: an embedding file is `vectors` x 768 numbers and says nothing about
    the templates that shaped it. Runs are split on the banner `train` writes, and the last one with
    a `wrote` line is the one whose files are on disk -- a run that failed or was stopped left the
    previous run's files there, so it is not the one to report.
    """
    try:
        text = Path(logfile).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    runs = [r for r in re.split(r"^=+ (?=\d{4}-)", text, flags=re.M) if " wrote " in r]
    if not runs:
        return None
    run, out = runs[-1], {}
    if m := re.search(r"(\d{4}-\d\d-\d\d) [\d:]+ \S+ \((.+?)\) =+", run):
        out["when"], out["checkpoint"] = m.group(1), m.group(2)
    if m := re.search(r"training (\d+) steps at lr \S+ \([a-z_]+\), (\w+) templates", run):
        out["steps"], out["kind"] = int(m.group(1)), m.group(2)
    if m := re.search(r"(\d+) pictures? at (\d+)px", run):
        out["pictures"], out["size"] = int(m.group(1)), int(m.group(2))
    if m := re.search(r" wrote \S+ \u00b7 (\d+) vectors? \u00b7 (\d+)/(\d+) steps", run):
        out["vectors"], out["done"] = int(m.group(1)), int(m.group(2))
    return out or None


def plan(job: TrainJob) -> dict:
    """Steps and vectors for this job, without loading anything. The page shows it; `train` uses it."""
    prof = PROFILES.get(job.kind, PROFILES["style"])
    return dict(prof.get(job.speed) or prof["quality"])


def check(job: TrainJob) -> None:
    """Everything that can be refused before a model is loaded. Raises TrainError, which the page
    shows as a sentence: a run that cannot work should not cost a model load to find out."""
    if not VALID.match(job.token or ""):
        raise TrainError("the trigger word has to start with a letter and be letters, digits, - or _ "
                         "(it is matched in a prompt as a whole word, so no spaces)")
    if job.family not in ("sd15", "sd2"):
        raise TrainError("textual inversion here is SD 1.5 / SD 2.x only — SDXL has two text encoders, "
                         "so its embeddings need two sets of vectors and DWARP does not load them")
    missing = [p for p in job.images if not Path(p).is_file()]
    if missing:
        raise TrainError(f"{len(missing)} of the pictures are not there any more "
                         f"(first: {Path(missing[0]).name})")
    if len(job.images) < 3:
        raise TrainError("a word needs at least 3 pictures to be any one thing; 5 to 20 is the usual range")
    if not job.checkpoint or not Path(job.checkpoint).is_file():
        raise TrainError("no checkpoint to train against — pick a model first")
    out = Path(job.out_dir or ".")
    if not out.is_dir():
        raise TrainError(f"the embeddings folder is not there: {out}")
    if not job.overwrite and (have := existing(job)):
        raise TrainError(f"there is already an embedding called {job.token} ({len(have)} file"
                         f"{'s' * (len(have) > 1)}) — pick another trigger word, or train over it on purpose")


def dest_path(job: TrainJob, step: int = 0) -> Path:
    """Where a save lands. DWARP (and A1111) read `name-1234` as step 1234 of `name`, and the
    Embedding row already offers those as a second dropdown -- so saving along the way is not a
    debugging aid, it is the feature: 3000 steps is often past the point where a style was at its
    best, and the only way to know is to have the earlier ones to go back to."""
    return Path(job.out_dir) / (f"{job.token}-{step}.safetensors" if step else f"{job.token}.safetensors")


#: Every extension modelscan reads an embedding from, so the clash check sees them all.
EMBED_EXTS = (".safetensors", ".pt", ".bin")


def existing(job: TrainJob) -> list:
    """Every file this trigger would clash with: the ones it writes, and any embedding already
    answering to the same word.

    The picker keys on the file NAME, not the format, so a `waterpaint.pt` downloaded in 2023 and a
    fresh `waterpaint.safetensors` are one word with two files -- whichever the scan reaches first
    wins and the other is invisible. Asking only about .safetensors let that happen quietly.
    """
    d = Path(job.out_dir)
    if not d.is_dir():
        return []
    pats = [f"{job.token}{e}" for e in EMBED_EXTS] + [f"{job.token}-[0-9]*{e}" for e in EMBED_EXTS]
    return sorted({f for pat in pats for f in d.glob(pat) if f.is_file()})


def save(path: Path, vecs: torch.Tensor) -> Path:
    """One tensor, `emb_params`, written whole. A half-written file in the embeddings folder is a
    file the picker offers and the renderer then fails on, so it lands under a temporary name and
    is moved into place -- a rename on the same volume, which is atomic."""
    from safetensors.torch import save_file
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".part")
    save_file({"emb_params": vecs.detach().to("cpu", torch.float32).contiguous()}, str(tmp))
    tmp.replace(path)
    return path


def caption_of(path) -> str:
    """What <picture>.txt says, or "". The A1111 convention, so a set captioned anywhere else --
    a WebUI, a BLIP tool, Explorer -- is already captioned for this."""
    try:
        txt = Path(path).with_suffix(".txt")
        return " ".join(txt.read_text(encoding="utf-8", errors="replace").split())[:300] if txt.is_file() else ""
    except OSError:
        return ""


def _dataset(paths, size: int, flip: bool, rng: random.Random):
    """The pictures as [-1, 1] tensors at the training size, cropped on the short side, each with
    its caption (or "").

    Read once and kept in memory: a dataset here is a handful of pictures, and a few hundred
    megabytes of RAM is cheaper than decoding the same JPEG three thousand times.
    """
    out = []
    for p in paths:
        with Image.open(p) as im:
            im = im.convert("RGB")
            w, h = im.size
            k = size / min(w, h)                # short side to the training size, the rest cropped
            im = im.resize((max(size, round(w * k)), max(size, round(h * k))), Image.LANCZOS)
            out.append((np.asarray(im, dtype=np.uint8), caption_of(p)))
    if not out:
        raise TrainError("no pictures could be read")
    return out


def _batch(arrs, size: int, flip: bool, rng: random.Random, device):
    """One picture, cropped somewhere and maybe flipped, with its caption. The crop is the only
    augmentation that earns its place: the same pixels every step is how a 6-picture dataset is
    memorised."""
    a, words = arrs[rng.randrange(len(arrs))]
    h, w = a.shape[:2]
    y = rng.randint(0, h - size) if h > size else 0
    x = rng.randint(0, w - size) if w > size else 0
    a = a[y:y + size, x:x + size]
    if flip and rng.random() < 0.5:
        a = a[:, ::-1]
    t = torch.from_numpy(np.ascontiguousarray(a)).to(device, torch.float32).permute(2, 0, 1)[None]
    return t / 127.5 - 1.0, words


def train(job: TrainJob, progress=lambda *a: None, cancelled: Callable[[], bool] = lambda: False,
          log: Callable[[str], None] = print) -> Path:
    """Train the word, with every line of the log written to a file as it happens.

    The job log lives in the server's memory, so a machine that locks up or loses power takes it
    with it -- and the line you needed is the last one, the CUDA error or the step it died on.
    `<embeddings>/<token>.log` is appended to as the run goes, flushed a line at a time, and the
    traceback of anything that escapes goes in after it.
    """
    logfile = Path(job.out_dir or ".") / f"{job.token or 'train'}.log"
    try:
        fh = open(logfile, "a", encoding="utf-8", buffering=1)
        fh.write(f"\n==== {time.strftime('%Y-%m-%d %H:%M:%S')} {job.token} "
                 f"({Path(job.checkpoint).name}) ====\n")
    except OSError:
        fh = None                                  # a log is never a reason to refuse a training

    def tee(line):
        if fh:
            fh.write(f"{time.strftime('%H:%M:%S')} {line}\n")
        log(line)

    try:
        return _train(job, progress, cancelled, tee)
    except BaseException:
        if fh:
            fh.write(traceback.format_exc())
        raise
    finally:
        if fh:
            fh.close()


def _sweep(stale: set, wrote: list, out_dir, token: str, log) -> None:
    """Delete what the run before left behind that this one did not write over.

    Only ever called once this run has a final file on disk, so a training that fails or is stopped
    early leaves the old word exactly as it was.
    """
    kept = {f.name for f in wrote}
    gone = [n for n in stale if n not in kept]
    for n in gone:
        try:
            (Path(out_dir) / n).unlink()
        except OSError:
            pass
    if gone:
        log(f"cleared {len(gone)} file{'s' * (len(gone) > 1)} left over from the previous {token}")


def _train(job: TrainJob, progress, cancelled: Callable[[], bool], log: Callable[[str], None]) -> Path:
    """Train `job.token` on `job.images` and write it into the embeddings folder.

    Returns the file it wrote. A cancelled run still writes one: the vectors trained so far are
    what they are, and throwing away twenty minutes because you stopped at nineteen is not a
    kindness. The log says how far it got, and the file can be trained over.
    """
    check(job)
    import diffusers

    t0 = time.time()
    device = torch.device("cuda")
    p = plan(job)
    steps, vectors = int(p["steps"]), int(p["vectors"])
    rng = random.Random(job.seed or 0)
    torch.manual_seed(job.seed or 0)

    # Training over a word replaces it, and the replacing happens at the END. Deleting first cost
    # a finished word to a training that then could not load its checkpoint: twelve files gone and
    # nothing to show for it. What this run writes overwrites by name as it goes; what is left of
    # the run before -- steps past this one's length -- is cleared once there is something to clear
    # it for. Nothing is deleted on a run that never got going.
    stale = {f.name for f in existing(job)} if job.overwrite else set()
    if stale:
        log(f"training over {job.token}: {len(stale)} file{'s' * (len(stale) > 1)} from before, "
            f"replaced as this run writes them")
    wrote: list[Path] = []

    progress("loading", 0, steps, "loading the model")
    vram.check(job.vram_ceiling, "before loading")
    # The same loading the renderer does, or a checkpoint that renders will not train. SD 2 needs
    # the community architecture config (Stability took its repos off the Hub), and an SD 2 .ckpt
    # is a pytorch-lightning pickle that diffusers' strict loader refuses outright -- it is
    # converted once to fp16 safetensors under models/converted, which is the same cache a render
    # fills and reads.
    source, extra = job.checkpoint, {}
    if job.family == "sd2":
        from models import ckpt_to_safetensors, converted_path, sd2_prediction

        v = sd2_prediction(Path(job.checkpoint)) == "v_prediction"
        extra["config"] = "sd2-community/stable-diffusion-2-1" if v else "sd2-community/stable-diffusion-2-1-base"
        if job.checkpoint.lower().endswith(".ckpt"):
            conv = converted_path(Path(job.checkpoint), Path(__file__).resolve().parents[1] / "models" / "converted")
            if not conv.is_file():
                log(f"converting {Path(job.checkpoint).name} to safetensors (once)")
            source = str(conv if conv.is_file() else ckpt_to_safetensors(Path(job.checkpoint), conv, log))
    pipe = diffusers.StableDiffusionPipeline.from_single_file(
        source, torch_dtype=torch.float16, disable_mmap=True,     # mmap on a HDD = access violation
        safety_checker=None, requires_safety_checker=False, **extra)
    tok, enc, vae, unet = pipe.tokenizer, pipe.text_encoder, pipe.vae, pipe.unet
    sched_kw = {}
    if job.family == "sd2":                      # 768-v models predict v, 512 base models noise
        from models import sd2_prediction
        sched_kw["prediction_type"] = sd2_prediction(Path(job.checkpoint))
    sched = diffusers.DDPMScheduler.from_config(pipe.scheduler.config, **sched_kw)   # training's schedule, not the sampler's
    pred_type = getattr(sched.config, "prediction_type", "epsilon")

    # The new word, as `vectors` tokens: the trigger itself plus token_1, token_2... which is the
    # layout diffusers writes and reads, so a multi-vector file needs nothing special at load time.
    names = [job.token] + [f"{job.token}_{i}" for i in range(1, vectors)]
    if tok.add_tokens(names) != vectors:
        raise TrainError(f"{job.token} is already a word this model knows — pick a trigger that is not "
                         f"English (people usually make one up, like 'xyzstyle')")
    ids = tok.convert_tokens_to_ids(names)
    enc.resize_token_embeddings(len(tok))
    table = enc.get_input_embeddings().weight

    # Where the vectors start. A random start trains slower and lands somewhere arbitrary; starting
    # from a real word that is already in the right neighbourhood ("art", or whatever the thing is)
    # is the single cheapest thing you can do for a short run.
    seed_word = job.init_word.strip() or ("art" if job.kind == "style" else "thing")
    seed_ids = tok.encode(seed_word, add_special_tokens=False) or tok.encode("thing", add_special_tokens=False)
    with torch.no_grad():
        for n, i in enumerate(ids):
            table[i] = table[seed_ids[n % len(seed_ids)]].clone()
    log(f"{job.token}: {vectors} vector{'s' * (vectors > 1)} starting from “{seed_word}”")

    # Frozen: everything. The only thing with a gradient is the embedding table, and all but the
    # new rows of that are put back after every step (below) -- which is what makes this textual
    # inversion rather than a very slow finetune of CLIP.
    vae.requires_grad_(False)
    unet.requires_grad_(False)
    enc.requires_grad_(False)
    enc.get_input_embeddings().requires_grad_(True)
    enc.to(device, torch.float32)              # the one part that must carry gradients cleanly
    # The VAE encodes one picture per step -- nothing next to the UNet -- and fp16 encodes are the
    # classic source of a silent NaN that turns the loss into nothing an hour in. It stays fp32.
    vae.to(device, torch.float32)
    unet.to(device)
    unet.enable_gradient_checkpointing()       # frozen, but its activations are the path back to the vectors
    enc.gradient_checkpointing_enable()
    vae.enable_slicing()

    arrs = _dataset(job.images, job.size, job.flip, rng)
    capped = sum(1 for _, w in arrs if w)
    log(f"{len(arrs)} picture{'s' * (len(arrs) > 1)} at {job.size}px, "
        f"{'flipped both ways, ' if job.flip else ''}cropped fresh each step"
        + (f", {capped} captioned" if capped else ""))

    style = job.kind == "style"
    templates = STYLE_TEMPLATES if style else SUBJECT_TEMPLATES
    worded = STYLE_FILEWORDS if style else SUBJECT_FILEWORDS
    phrase = " ".join(names)                   # a multi-vector word is its tokens, in order
    # No weight decay: it pulls every number toward zero, and a token embedding near zero is a word
    # that says nothing. (The optimizer is handed the whole table because that is the one Parameter
    # there is; every row but ours is put back after each step, so only ours actually move.)
    opt = torch.optim.AdamW([table], lr=LR, weight_decay=0.0, eps=1e-8)
    scaler = torch.amp.GradScaler("cuda")
    frozen = table.detach().clone()            # every row as it was: the ones not being trained go back
    keep = torch.ones(len(tok), dtype=torch.bool, device=device)
    keep[ids] = False                          # ...all except ours

    # Five saves along the way, on a round number, so the second dropdown has somewhere to go back to.
    # Every ~12th of the run, and never more than 250 steps apart: a step saved is a step a crash
    # cannot take, and these files are a few hundred KB each.
    every = min(250, max(100, round(steps / 12 / 50) * 50))
    log(f"training {steps} steps at lr {LR} ({pred_type}), {job.kind} templates, saving every {every}")
    progress("training", 0, steps, "training")
    last, losses, done = time.time(), [], 0
    for i in range(steps):
        if cancelled():
            log(f"cancelled at step {i} of {steps}")
            break
        if i % 25 == 0:
            vram.check(job.vram_ceiling, f"at step {i + 1}")
        px, words = _batch(arrs, job.size, job.flip, rng, device)
        # A captioned picture gets a sentence with room for its caption; an uncaptioned one gets the
        # plain template. Mixing the two in one set is fine -- each picture is asked the question it
        # can answer.
        sentence = (worded[rng.randrange(len(worded))].format(w=words, t=phrase) if words
                    else templates[rng.randrange(len(templates))].format(phrase))
        text = tok(sentence, padding="max_length", truncation=True, max_length=tok.model_max_length,
                   return_tensors="pt").input_ids.to(device)
        with torch.no_grad():
            lat = vae.encode(px.float()).latent_dist.sample() * vae.config.scaling_factor
        noise = torch.randn_like(lat)
        t = torch.randint(0, sched.config.num_train_timesteps, (lat.shape[0],), device=device).long()
        noisy = sched.add_noise(lat, noise, t)
        target = noise if pred_type == "epsilon" else sched.get_velocity(lat, noise, t)
        with torch.autocast("cuda", dtype=torch.float16):
            cond = enc(text)[0]
            pred = unet(noisy.to(unet.dtype), t, encoder_hidden_states=cond.to(unet.dtype)).sample
        loss = F.mse_loss(pred.float(), target.float())
        scaler.scale(loss).backward()
        # A warm-up, because a cold start at 5e-3 can throw the vectors somewhere they never come
        # back from, and a cosine tail, because the last few hundred steps should be settling
        # rather than still searching.
        warm = max(1, int(steps * WARMUP))
        lr = LR * ((i + 1) / warm if i < warm else 0.5 * (1 + np.cos(np.pi * (i - warm) / max(1, steps - warm))))
        for g in opt.param_groups:
            g["lr"] = float(lr)
        scaler.step(opt)
        scaler.update()
        opt.zero_grad(set_to_none=True)
        with torch.no_grad():                  # everything but our rows goes back to how it was
            table[keep] = frozen[keep]
        losses.append(loss.item())
        done = i + 1
        if done % 10 == 0 or done == steps:
            progress("training", done, steps, f"step {done}/{steps}")
        if done % every == 0 and done < steps:
            wrote.append(save(dest_path(job, done), table.detach()[ids]))
            log(f"saved {job.token}-{done} · step {done} is pickable in the Embedding row")
        if time.time() - last > 20:
            mean = sum(losses[-200:]) / len(losses[-200:])
            per = (time.time() - t0) / done
            log(f"step {done}/{steps} · loss {mean:.4f} · {per:.2f}s/step · "
                f"~{(steps - done) * per / 60:.0f} min left")
            last = time.time()

    if not done:
        raise TrainError("stopped before the first step — nothing was trained")
    out = save(dest_path(job), table.detach()[ids])
    wrote.append(out)
    # Only now, with a final file on disk, is anything of the run before deleted.
    _sweep(stale, wrote, job.out_dir, job.token, log)
    took = time.time() - t0
    m, s = divmod(round(took), 60)
    log(f"wrote {out.name} · {vectors} vector{'s' * (vectors > 1)} · {done}/{steps} steps · {m}m {s:02d}s"
        + (" (stopped early, and saved as it stands)" if done < steps else ""))
    log(f"type {job.token} in a prompt to use it — it is in the Embedding picker now")
    # The pipeline held a resized text encoder and a UNet; both go, so the next render loads its own.
    del pipe, enc, vae, unet, table, frozen
    torch.cuda.empty_cache()
    return out
