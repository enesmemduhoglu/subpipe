"""İş kaydı + tek worker'lı kuyruk.

Her iş `jobs/<id>/` altında yaşar:

    job.json          durum (bu modülün Job modeli)
    source.<ext>      yüklenen video (yükleme sürerken source.part)
    cues.json         kontrol ekranında düzenlenen iki dilli cue'lar
    subs.ass, fonts/  render'ın çalışma dizini
    out/              <stem>_sub.mp4, <stem>.tr.srt, <stem>.en.srt

Ağır iş (transkripsiyon, çeviri, encode) tek bir thread'de sırayla yapılıyor:
4K encode CPU'yu dolduruyor, paralel iki iş ikisini de yavaşlatırdı.
Transkripsiyon/segment/çeviri cache'i `work/<video-hash>/`'te paylaşılıyor.
"""

from __future__ import annotations

import queue
import re
import shutil
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

from .. import qa as qa_mod
from ..cache import Stage, workdir
from ..cli import LOCAL_CONFIG, burn, run_pipeline
from ..config import Config, load_config
from ..models import BilingualCue, SegmentDoc, TranslateDoc, VideoMeta
from ..stages.segment import split_lines
from .settings import Settings

Status = Literal["uploading", "queued", "running", "review", "done", "error"]
Phase = Literal["prepare", "render"]

ALLOWED_EXT = {"mp4", "mov", "m4v", "mkv", "webm"}
MAX_LOG = 300


class Job(BaseModel):
    id: str
    owner: str
    filename: str
    ext: str
    size: int
    names: str = ""
    skip_review: bool = False
    created: float = Field(default_factory=time.time)
    updated: float = Field(default_factory=time.time)
    status: Status = "uploading"
    phase: Phase = "prepare"
    stage: str = ""
    error: str = ""
    log: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)
    duration: float = 0.0
    width: int = 0
    height: int = 0
    rendered: bool = False

    @property
    def stem(self) -> str:
        """İndirme adları için güvenli kök. Yol olarak ASLA kullanıcı adı kullanılmaz."""
        raw = Path(self.filename).stem
        safe = re.sub(r"[^\w\-]+", "_", raw, flags=re.UNICODE).strip("_")
        return safe[:60] or "video"


def issues_by_cue(issues: list[str]) -> dict[int, list[str]]:
    """qa.check satırlarını ("#3 [ 5.27- 6.65] TR okuma hızı ...") cue'ya eşle."""
    out: dict[int, list[str]] = {}
    for line in issues:
        m = re.match(r"#(\d+)\s+\[[^\]]*\]\s*(.*)", line)
        if m:
            out.setdefault(int(m.group(1)) - 1, []).append(m.group(2))
    return out


class JobStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.root = settings.jobs_dir
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._jobs: dict[str, Job] = {}
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._pending: list[str] = []  # kuyruk sırası (görüntüleme için)
        self._load()

    # ---- kayıt ---------------------------------------------------------
    def _load(self) -> None:
        for p in sorted(self.root.glob("*/job.json")):
            try:
                job = Job.model_validate_json(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            self._jobs[job.id] = job

    def dir(self, job: Job) -> Path:
        return self.root / job.id

    def source(self, job: Job) -> Path:
        return self.dir(job) / f"source.{job.ext}"

    def part(self, job: Job) -> Path:
        return self.dir(job) / "source.part"

    def out_dir(self, job: Job) -> Path:
        return self.dir(job) / "out"

    def save(self, job: Job) -> None:
        with self._lock:
            job.updated = time.time()
            self._jobs[job.id] = job
            d = self.dir(job)
            d.mkdir(parents=True, exist_ok=True)
            tmp = d / "job.json.tmp"
            tmp.write_text(job.model_dump_json(indent=2), encoding="utf-8")
            tmp.replace(d / "job.json")

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def list_for(self, owner: str) -> list[Job]:
        with self._lock:
            jobs = [j for j in self._jobs.values() if j.owner == owner]
        return sorted(jobs, key=lambda j: j.created, reverse=True)

    def create(self, owner: str, filename: str, size: int, names: str, skip_review: bool) -> Job:
        ext = Path(filename).suffix.lower().lstrip(".")
        if ext not in ALLOWED_EXT:
            raise ValueError(f"Desteklenmeyen dosya türü: .{ext or '?'} "
                             f"(izinli: {', '.join(sorted(ALLOWED_EXT))})")
        if size <= 0:
            raise ValueError("Dosya boş")
        if size > self.settings.max_upload_bytes:
            raise ValueError(f"Dosya çok büyük (en fazla {self.settings.max_upload_mb} MB)")
        job = Job(id=uuid.uuid4().hex[:12], owner=owner, filename=Path(filename).name[:200],
                  ext=ext, size=size, names=names.strip()[:500], skip_review=skip_review)
        self.save(job)
        return job

    def received(self, job: Job) -> int:
        if self.source(job).exists():
            return job.size
        p = self.part(job)
        return p.stat().st_size if p.exists() else 0

    # ---- kuyruk ------------------------------------------------------
    def enqueue(self, job: Job, phase: Phase) -> None:
        with self._lock:
            job.status, job.phase, job.error, job.stage = "queued", phase, "", ""
            self.save(job)
            if job.id not in self._pending:
                self._pending.append(job.id)
                self._queue.put(job.id)

    def position(self, job: Job) -> int:
        with self._lock:
            return self._pending.index(job.id) + 1 if job.id in self._pending else 0

    def recover(self) -> None:
        """Sunucu yarıda kapandıysa bekleyen/çalışan işleri yeniden kuyruğa al."""
        with self._lock:
            for job in sorted(self._jobs.values(), key=lambda j: j.created):
                if job.status in ("queued", "running"):
                    self.enqueue(job, job.phase)

    def start(self) -> None:
        self.recover()
        threading.Thread(target=self._worker, name="subpipe-worker", daemon=True).start()
        threading.Thread(target=self._janitor, name="subpipe-janitor", daemon=True).start()

    def _worker(self) -> None:
        while True:
            job_id = self._queue.get()
            job = self.get(job_id)
            try:
                if job is not None and job.status == "queued":
                    self.process(job)
            finally:
                with self._lock:
                    if job_id in self._pending:
                        self._pending.remove(job_id)

    def _janitor(self) -> None:
        while True:
            self.cleanup()
            time.sleep(3600)

    def cleanup(self) -> int:
        cutoff = time.time() - self.settings.retention_days * 86400
        removed = 0
        with self._lock:
            old = [j for j in self._jobs.values()
                   if j.updated < cutoff and j.status not in ("queued", "running")]
            for job in old:
                shutil.rmtree(self.dir(job), ignore_errors=True)
                del self._jobs[job.id]
                removed += 1
        return removed

    # ---- iş ----------------------------------------------------------
    def config_for(self, job: Job) -> Config:
        base = load_config(LOCAL_CONFIG if LOCAL_CONFIG.exists() else "config.yaml")
        prompt = ", ".join(p for p in (job.names.strip(), base.transcribe.prompt.strip()) if p)
        # Temel config'teki replacements videoya özel ("50 minutes" -> "15
        # minutes"); yeni videolara taşınırsa onları bozar. İsim hataları
        # kontrol ekranında elle düzeltiliyor.
        transcribe = base.transcribe.model_copy(update={"prompt": prompt, "replacements": {}})
        target = base.render.target.model_copy(update={"mode": "auto"})
        render = base.render.model_copy(update={"target": target})
        caption = base.caption.model_copy(update={"enabled": False})
        return base.model_copy(update={"transcribe": transcribe, "render": render,
                                       "caption": caption})

    def _logger(self, job: Job):
        def log(stage: str, msg: str, level: str = "info") -> None:
            line = f"[{stage}] {msg}" if stage else msg
            with self._lock:
                if stage:
                    job.stage = stage
                job.log = (job.log + [line])[-MAX_LOG:]
                self.save(job)
        return log

    def cues(self, job: Job) -> list[BilingualCue]:
        p = self.dir(job) / "cues.json"
        if not p.exists():
            return []
        return TranslateDoc.model_validate_json(p.read_text(encoding="utf-8")).cues

    def _write_cues(self, job: Job, cues: list[BilingualCue]) -> None:
        (self.dir(job) / "cues.json").write_text(
            TranslateDoc(cues=cues).model_dump_json(indent=2), encoding="utf-8")

    def _cached(self, job: Job) -> tuple[VideoMeta, list]:
        wd = workdir(self.source(job))
        meta = VideoMeta.model_validate(Stage(wd, "meta").read_json())
        st_seg = Stage(wd, "segment")
        dropped = SegmentDoc.model_validate(st_seg.read_json()).dropped if st_seg.out.exists() else []
        return meta, dropped

    def _burn(self, job: Job, cfg: Config, render: bool) -> list[str]:
        meta, dropped = self._cached(job)
        return burn(self.source(job), self.cues(job), dropped, meta, cfg,
                    self.dir(job) / "subs.ass", self.out_dir(job), job.stem,
                    self._logger(job), render=render, qa_path=self.dir(job) / "qa.md")

    def process(self, job: Job) -> None:
        with self._lock:
            job.status = "running"
            self.save(job)
        log = self._logger(job)
        try:
            cfg = self.config_for(job)
            if job.phase == "prepare":
                run_pipeline(self.source(job), cfg, upto="translate",
                             out_dir=self.out_dir(job), log=log, stem=job.stem)
                wd = workdir(self.source(job))
                self._write_cues(job, TranslateDoc.model_validate(
                    Stage(wd, "translate").read_json()).cues)
                job.issues = self._burn(job, cfg, render=False)
                if job.skip_review:
                    job.phase = "render"
                else:
                    job.status = "review"
                    self.save(job)
                    return
            job.issues = self._burn(job, cfg, render=True)
            job.status, job.rendered = "done", True
            self.save(job)
        except Exception as exc:
            traceback.print_exc()
            log("hata", str(exc)[-1500:], "warn")
            with self._lock:
                job.status, job.error = "error", (str(exc) or type(exc).__name__)[-1500:]
                self.save(job)

    # ---- düzenleme ----------------------------------------------------
    def update_cues(self, job: Job, edits: list[dict[str, str]]) -> list[str]:
        cues = self.cues(job)
        if len(edits) != len(cues):
            raise ValueError(f"cue sayısı değişemez ({len(cues)} bekleniyordu, {len(edits)} geldi)")
        cfg = self.config_for(job)
        c = cfg.cues
        new: list[BilingualCue] = []
        for cue, e in zip(cues, edits):
            en = " ".join(str(e.get("en", "")).split())
            tr = " ".join(str(e.get("tr", "")).split())
            new.append(cue.model_copy(update={
                "en_lines": split_lines(en, c.max_chars_per_line, c.max_lines) if en else [],
                "tr_lines": split_lines(tr, c.max_chars_per_line, c.max_lines) if tr else [],
            }))
        self._write_cues(job, new)
        meta, dropped = self._cached(job)
        issues = qa_mod.check(new, dropped, cfg)
        with self._lock:
            job.issues = issues
            self.save(job)
        return issues


def probe_upload(store: JobStore, job: Job) -> None:
    """Yükleme bitince: dosyayı yerine koy, süreyi ölç, uygunsa kuyruğa al."""
    from ..stages import audio as audio_mod

    part, src = store.part(job), store.source(job)
    part.replace(src)
    try:
        meta = audio_mod.probe(src)
    except Exception as exc:
        job.status, job.error = "error", f"Video okunamadı: {exc}"[-1500:]
        store.save(job)
        return
    job.duration, job.width, job.height = meta.duration, meta.width, meta.height
    if meta.duration > store.settings.max_seconds:
        job.status = "error"
        job.error = (f"Video {meta.duration:.0f} sn; en fazla {store.settings.max_seconds} sn "
                     "kabul ediliyor (API maliyeti için sınır).")
        store.save(job)
        return
    store.enqueue(job, "prepare")


def job_json(store: JobStore, job: Job, with_cues: bool = False) -> dict:
    data = job.model_dump(exclude={"owner"})
    data["received"] = store.received(job)
    data["position"] = store.position(job)
    out = store.out_dir(job)
    data["files"] = {
        kind: (out / name).exists()
        for kind, name in file_names(job).items()
    }
    if with_cues:
        by_cue = issues_by_cue(job.issues)
        data["cues"] = [
            {"start": c.start, "end": c.end, "en": " ".join(c.en_lines),
             "tr": " ".join(c.tr_lines), "issues": by_cue.get(i, [])}
            for i, c in enumerate(store.cues(job))
        ]
    return data


def file_names(job: Job) -> dict[str, str]:
    return {"mp4": f"{job.stem}_sub.mp4", "tr.srt": f"{job.stem}.tr.srt",
            "en.srt": f"{job.stem}.en.srt"}


__all__ = ["Job", "JobStore", "probe_upload", "job_json", "file_names", "issues_by_cue",
           "ALLOWED_EXT"]
