"""One render at a time, in a worker thread, with live snapshots for the page (SSE)."""
from __future__ import annotations

import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path

TERMINAL = {"completed", "cancelled", "failed"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Job:
    def __init__(self, kind: str, run_id: str, payload: dict):
        self.id = uuid.uuid4().hex
        self.kind = kind                 # render | video | train
        self.run_id = run_id
        self.payload = payload
        self.state = self.stage = "queued"
        self.message = "waiting for the renderer"
        self.frame = self.total_frames = 0
        self.progress = 0.0
        self.logs: list[str] = []
        self.error = self.traceback = None
        self.cancel_requested = False
        self.live_prompts: dict | None = None   # prompt travel sent mid-run, picked up before the next frame
        self.prompt_keys: list | None = None    # the keyframes the render is using now
        self.prompt_blend = 0
        self.created_at, self.started_at, self.finished_at = _now(), None, None
        self.revision = 0

    def snapshot(self) -> dict:
        return {k: getattr(self, k) for k in (
            "id", "kind", "run_id", "state", "stage", "message", "frame", "total_frames", "progress",
            "logs", "error", "traceback", "cancel_requested", "created_at", "started_at", "finished_at",
            "revision", "prompt_keys", "prompt_blend")} | {
            "logs": list(self.logs),
            # Whether this render has a style ref at all. The panel only offers a live swap when it
            # does: putting one on mid-render would mean loading the IP-Adapter into the UNet, which
            # is a different job from encoding a picture and not one to do between frames.
            "style_ref": bool(((self.payload or {}).get("job") or {}).get("style_image"))}


class JobManager:
    def __init__(self):
        self._jobs: dict[str, Job] = {}
        self._queue: list[Job] = []
        self._cond = threading.Condition()
        threading.Thread(target=self._loop, daemon=True).start()

    # -------------------------------------------------------------- public
    def submit(self, kind: str, run_id: str, payload: dict) -> Job:
        job = Job(kind, run_id, payload)
        with self._cond:
            self._jobs[job.id] = job
            self._queue.append(job)
            self._cond.notify_all()
        return job

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def list(self) -> list[dict]:
        return [j.snapshot() for j in sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)]

    def busy(self) -> bool:
        return any(j.state not in TERMINAL for j in self._jobs.values())

    def cancel(self, job_id: str) -> Job | None:
        job = self._jobs.get(job_id)
        if job:
            with self._cond:
                job.cancel_requested = True
                if job.state == "queued":
                    job.state = job.stage = "cancelled"
                    job.message = "cancelled before starting"
                self._touch(job)
        return job

    def set_prompts(self, job_id: str, prompts: dict) -> Job | None:
        job = self._jobs.get(job_id)
        if job and job.kind == "render" and job.state not in TERMINAL:
            with self._cond:
                # merged with an edit not yet picked up: newer keys / blend / live prompt win
                job.live_prompts = {**(job.live_prompts or {}), **prompts}
                self._touch(job)
        return job

    def _keys(self, job: Job, keys: list, blend: int):
        with self._cond:
            job.prompt_keys, job.prompt_blend = [list(k) for k in keys], blend
            self._touch(job)

    def _take_prompts(self, job: Job) -> dict | None:
        with self._cond:
            prompts, job.live_prompts = job.live_prompts, None
            return prompts

    def wait_for_change(self, job: Job, revision: int, timeout: float = 15.0) -> dict:
        with self._cond:
            self._cond.wait_for(lambda: job.revision != revision or job.state in TERMINAL, timeout=timeout)
            return job.snapshot()

    # -------------------------------------------------------------- worker
    def _touch(self, job: Job):
        with self._cond:          # re-entrant (Condition wraps an RLock), safe from any caller
            job.revision += 1
            self._cond.notify_all()

    def _log(self, job: Job, line: str):
        with self._cond:
            stamp = time.strftime("%H:%M:%S")
            job.logs.append(f"[{stamp}] {line}")
            job.logs[:] = job.logs[-500:]
            self._touch(job)
        print(f"[{job.run_id}] {line}", flush=True)

    def _loop(self):
        while True:
            with self._cond:
                self._cond.wait_for(lambda: any(j.state == "queued" for j in self._queue))
                job = next(j for j in self._queue if j.state == "queued")
                self._queue.remove(job)
                job.state, job.stage, job.started_at = "running", "starting", _now()
                self._touch(job)
            try:
                self._run(job)
                with self._cond:
                    if job.cancel_requested:
                        job.state = job.stage = "cancelled"
                        job.message = f"cancelled at {'step' if job.kind == 'train' else 'frame'} {job.frame}"
                    else:
                        job.state = job.stage = "completed"
                        job.progress = 100.0
                        job.message = "done"
            except Exception as exc:  # noqa: BLE001 — surface everything to the page
                with self._cond:
                    job.state = job.stage = "failed"
                    job.error = f"{type(exc).__name__}: {exc}"
                    job.traceback = traceback.format_exc()
                    job.message = "failed"
                print(job.traceback, flush=True)
            finally:
                with self._cond:
                    job.finished_at = _now()
                    self._touch(job)

    def _run(self, job: Job):
        from engine.warp import RenderJob, assemble, render
        import runs

        if job.kind == "train":
            # A training is not a run: it writes one embedding into the models folder and nothing
            # into renders/. Everything else about it is a job like any other, which is the whole
            # reason it comes through here -- the queue, the log, Cancel and the SSE snapshot are
            # already built, and a trainer that owned its own thread would have to grow all four.
            from engine.train_ti import TrainJob, train

            def tprogress(stage, step, total, message):
                with self._cond:
                    job.stage, job.message = stage, message
                    job.frame, job.total_frames = step, total
                    job.progress = step / total * 100 if total else 0.0
                    self._touch(job)

            out = train(TrainJob.from_dict(job.payload["job"]), progress=tprogress,
                        cancelled=lambda: job.cancel_requested,
                        log=lambda line: self._log(job, line))
            job.payload["wrote"] = str(out)
            return

        run_path = runs.run_dir(job.run_id)
        if job.kind == "video":
            job.stage, job.message = "assembling", "assembling mp4"
            self._touch(job)
            assemble(str(run_path), job.payload["fps"], log=lambda line: self._log(job, line))
            self._log(job, "assembled video.mp4")
            return

        rj = RenderJob.from_dict({**job.payload["job"], "out_dir": str(run_path)})

        def progress(stage, frame, total, message):
            with self._cond:
                job.stage, job.message = stage, message
                job.frame, job.total_frames = frame, total
                job.progress = frame / total * 100 if total else 0.0
                self._touch(job)

        t0 = time.time()
        written = render(rj, progress=progress, cancelled=lambda: job.cancel_requested,
                         log=lambda line: self._log(job, line), live=lambda: self._take_prompts(job),
                         on_keys=lambda keys, blend: self._keys(job, keys, blend))
        if len(written) > 1:
            # Stopped part-way is still rendered: the frames cost what they cost, so they get an mp4
            # like any other run and can be played, downloaded, enhanced or fed back in.
            job.stage, job.message = "assembling", "assembling mp4"
            self._touch(job)
            assemble(str(run_path), job.payload.get("fps", 24), log=lambda line: self._log(job, line))
            self._log(job, f"assembled video.mp4 ({len(written)} frames"
                           f"{', stopped early' if job.cancel_requested else ''})")
        elif written:
            # One frame is a picture, not a film. A Frame render used to get an mp4 anyway -- a
            # single-frame video that plays as a blink, that nothing on the page ever reaches for
            # (it offers the PNG instead, and the gif and the local enhance both refuse a still),
            # and that is most of the runs in a session spent trying things. The PNG is the output.
            # Anything that genuinely wants an mp4 can still ask for one: POST /api/runs/<id>/video
            # assembles it from the frames that are sitting right there.
            self._log(job, "one frame: the PNG is the output, no mp4")
        took = time.time() - t0
        m, sec = divmod(round(took), 60)
        h, m = divmod(m, 60)
        per = f", {took / len(written):.1f}s/frame" if written else ""
        self._log(job, f"total {f'{h}h ' if h else ''}{m}m {sec:02d}s{per}")
        # The render is over, so it stops being a folder and becomes what it made: the mp4 (or,
        # for a render that painted one frame, that PNG) moves up into the day folder carrying all
        # of its settings inside it, and the working files it was built on -- the clip re-extracted
        # at render size, the hint maps, the stack's cut-up layers, the debug snapshots -- go.
        # A render that FAILED keeps all of it: its half-written maps are the only thing there is
        # to look at when working out why.
        # Not gated on `written`: a Comfy Cloud render hands back no frames on purpose -- the mp4
        # came down whole, with its sound, and a frame list here would have the assembler rebuild
        # it and throw that away. finish() looks at what the folder actually holds, and returns
        # None when that is nothing, so a run with no output is left alone either way.
        try:
            landed = runs.finish(job.run_id)
            if landed:
                self._log(job, f"saved as {landed.name}")
        except Exception as exc:   # noqa: BLE001 -- the render is done; tidying is not worth failing it
            self._log(job, f"(could not tidy up: {type(exc).__name__}: {exc})")
