"""FastAPI uygulaması.

Uzun işler istekte beklenmiyor (Cloudflare ~100 sn'de keser): sayfa durumu
`GET /api/jobs/{id}` ile periyodik soruyor. Yükleme 100 MB tek-istek sınırına
takılmasın diye parça parça (`PUT .../upload?offset=N`).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .auth import current_user
from .jobs import Job, JobStore, file_names, job_json, probe_upload
from .settings import Settings

STATIC = Path(__file__).parent / "static"


class CreateJob(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0)
    names: str = Field(default="", max_length=500)
    skip_review: bool = False


class CueEdit(BaseModel):
    en: str = Field(default="", max_length=400)
    tr: str = Field(default="", max_length=400)


class CuesBody(BaseModel):
    cues: list[CueEdit]


def create_app(settings: Settings | None = None, start_worker: bool = True) -> FastAPI:
    settings = settings or Settings()
    store = JobStore(settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_worker:
            store.start()
        yield

    app = FastAPI(title="subpipe", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.state.store = store
    app.state.settings = settings

    @app.middleware("http")
    async def no_stale_static(request: Request, call_next):
        # Güncellemeden sonra eski JS/CSS'le çalışmasın: her seferinde ETag'le doğrula
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    def user(request: Request) -> str:
        return current_user(request, settings)

    def owned(job_id: str, who: str) -> Job:
        job = store.get(job_id)
        if job is None or job.owner != who:
            raise HTTPException(404, "İş bulunamadı")
        return job

    @app.get("/", include_in_schema=False)
    def index(who: str = Depends(user)):
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/me")
    def me(who: str = Depends(user)):
        return {"user": who, "chunk_bytes": settings.chunk_bytes,
                "max_upload_mb": settings.max_upload_mb, "max_seconds": settings.max_seconds}

    @app.get("/api/jobs")
    def list_jobs(who: str = Depends(user)):
        return [job_json(store, j) for j in store.list_for(who)]

    @app.post("/api/jobs", status_code=201)
    def create_job(body: CreateJob, who: str = Depends(user)):
        try:
            job = store.create(who, body.filename, body.size, body.names, body.skip_review)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return job_json(store, job)

    @app.put("/api/jobs/{job_id}/upload")
    async def upload(job_id: str, offset: int, request: Request, who: str = Depends(user)):
        job = owned(job_id, who)
        if job.status != "uploading":
            raise HTTPException(409, {"message": "Yükleme zaten tamamlandı",
                                      "received": store.received(job)})
        data = await request.body()
        if len(data) > settings.chunk_bytes:
            raise HTTPException(413, f"Parça en fazla {settings.chunk_mb} MB olabilir")
        received = store.received(job)
        if offset != received:
            # İstemci kaldığı yerden devam etsin
            raise HTTPException(409, {"message": "offset uyuşmuyor", "received": received})
        if received + len(data) > job.size:
            raise HTTPException(422, "Bildirilen dosya boyutu aşıldı")
        part = store.part(job)
        part.parent.mkdir(parents=True, exist_ok=True)
        with part.open("ab") as f:
            f.write(data)
        received += len(data)
        if received == job.size:
            probe_upload(store, job)
        return job_json(store, job)

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str, who: str = Depends(user)):
        job = owned(job_id, who)
        return job_json(store, job, with_cues=job.status in ("review", "done"))

    @app.put("/api/jobs/{job_id}/cues")
    def put_cues(job_id: str, body: CuesBody, who: str = Depends(user)):
        job = owned(job_id, who)
        if job.status not in ("review", "done"):
            raise HTTPException(409, "Bu aşamada düzenlenemez")
        try:
            store.update_cues(job, [c.model_dump() for c in body.cues])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return job_json(store, job, with_cues=True)

    @app.post("/api/jobs/{job_id}/render")
    def render(job_id: str, who: str = Depends(user)):
        job = owned(job_id, who)
        if job.status not in ("review", "done"):
            raise HTTPException(409, "Bu aşamada video oluşturulamaz")
        store.enqueue(job, "render")
        return job_json(store, job)

    @app.post("/api/jobs/{job_id}/retry")
    def retry(job_id: str, who: str = Depends(user)):
        job = owned(job_id, who)
        if job.status != "error" or not store.source(job).exists():
            raise HTTPException(409, "Yeniden denenecek bir iş yok")
        store.enqueue(job, job.phase)
        return job_json(store, job)

    @app.get("/api/jobs/{job_id}/files/{kind}")
    def download(job_id: str, kind: str, who: str = Depends(user)):
        job = owned(job_id, who)
        names = file_names(job)
        if kind not in names:
            raise HTTPException(404, "Böyle bir dosya yok")
        path = store.out_dir(job) / names[kind]
        if not path.exists():
            raise HTTPException(404, "Dosya henüz hazır değil")
        media = "video/mp4" if kind == "mp4" else "application/x-subrip"
        return FileResponse(path, media_type=media, filename=names[kind])

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
