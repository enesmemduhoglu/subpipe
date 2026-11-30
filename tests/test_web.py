import pytest
from fastapi.testclient import TestClient

from subpipe.models import BilingualCue, TranslateDoc, VideoMeta
from subpipe.web.app import create_app
from subpipe.web.jobs import issues_by_cue
from subpipe.web.settings import Settings


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("SUBPIPE_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("SUBPIPE_CHUNK_MB", "1")
    monkeypatch.setenv("SUBPIPE_MAX_SECONDS", "60")
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    return Settings()


@pytest.fixture
def app(settings):
    return create_app(settings, start_worker=False)


@pytest.fixture
def client(app):
    return TestClient(app)


@pytest.fixture
def fake_probe(monkeypatch):
    meta = {"value": VideoMeta(width=3840, height=2160, fps=30, duration=44)}
    monkeypatch.setattr("subpipe.stages.audio.probe", lambda path: meta["value"])
    return meta


def _create(client, size, name="Çeviri klip.mov"):
    r = client.post("/api/jobs", json={"filename": name, "size": size, "names": "Fatih Efe"})
    assert r.status_code == 201, r.text
    return r.json()


def test_chunked_upload_completes_and_queues(client, app, fake_probe):
    data = b"x" * (1024 * 1024 + 500)  # bir tam parça + artık
    job = _create(client, len(data))
    r = client.put(f"/api/jobs/{job['id']}/upload?offset=0", content=data[: 1024 * 1024])
    assert r.status_code == 200
    assert r.json()["received"] == 1024 * 1024
    assert r.json()["status"] == "uploading"  # eksik: kuyruğa girmedi

    r = client.put(f"/api/jobs/{job['id']}/upload?offset={1024 * 1024}", content=data[1024 * 1024:])
    body = r.json()
    assert body["status"] == "queued" and body["phase"] == "prepare"
    assert body["width"] == 3840 and body["duration"] == 44
    store = app.state.store
    src = store.source(store.get(job["id"]))
    assert src.name == "source.mov" and src.read_bytes() == data


def test_offset_mismatch_returns_current_size(client, fake_probe):
    job = _create(client, 10)
    client.put(f"/api/jobs/{job['id']}/upload?offset=0", content=b"abcd")
    r = client.put(f"/api/jobs/{job['id']}/upload?offset=0", content=b"abcd")
    assert r.status_code == 409
    assert r.json()["detail"]["received"] == 4


def test_oversized_chunk_rejected(client):
    job = _create(client, 3 * 1024 * 1024)
    r = client.put(f"/api/jobs/{job['id']}/upload?offset=0", content=b"x" * (1024 * 1024 + 1))
    assert r.status_code == 413


def test_too_long_video_is_rejected_before_api(client, fake_probe):
    fake_probe["value"] = VideoMeta(width=1080, height=1920, fps=30, duration=600)
    job = _create(client, 3)
    r = client.put(f"/api/jobs/{job['id']}/upload?offset=0", content=b"abc")
    assert r.json()["status"] == "error"
    assert "600" in r.json()["error"]


def test_bad_extension(client):
    r = client.post("/api/jobs", json={"filename": "notlar.exe", "size": 10})
    assert r.status_code == 422


def test_other_users_job_is_404(client, app):
    other = app.state.store.create("baska@ornek.com", "a.mp4", 10, "", False)
    assert client.get(f"/api/jobs/{other.id}").status_code == 404
    assert client.put(f"/api/jobs/{other.id}/upload?offset=0", content=b"x").status_code == 404
    assert all(j["id"] != other.id for j in client.get("/api/jobs").json())


def test_tunnel_request_without_access_config_is_refused(client):
    r = client.get("/api/me", headers={"Cf-Connecting-Ip": "203.0.113.9"})
    assert r.status_code == 503


def test_tunnel_request_without_token_is_401(settings, monkeypatch):
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "ekip.cloudflareaccess.com")
    monkeypatch.setenv("CF_ACCESS_AUD", "aud123")
    client = TestClient(create_app(Settings(), start_worker=False))
    # Çıplak e-posta başlığına güvenilmemeli
    r = client.get("/api/me", headers={"Cf-Connecting-Ip": "203.0.113.9",
                                       "Cf-Access-Authenticated-User-Email": "biri@ornek.com"})
    assert r.status_code == 401


def _review_job(app, monkeypatch):
    store = app.state.store
    job = store.create("local", "klip.mp4", 10, "", False)
    cues = [
        BilingualCue(start=1.0, end=3.0, en_lines=["Hello everyone"], tr_lines=["Herkese merhaba"], sentence_id=0),
        BilingualCue(start=3.1, end=5.0, en_lines=["see ya"], tr_lines=["görüşürüz"], sentence_id=1),
    ]
    (store.dir(job) / "cues.json").write_text(TranslateDoc(cues=cues).model_dump_json(), encoding="utf-8")
    job.status = "review"
    store.save(job)
    meta = VideoMeta(width=1080, height=1920, fps=30, duration=6)
    monkeypatch.setattr(store, "_cached", lambda j: (meta, []))
    return store, job


def test_edit_cues_resplits_and_keeps_timing(client, app, monkeypatch):
    store, job = _review_job(app, monkeypatch)
    long_tr = "Bugün yine Fatih Efe ile birlikteyiz ve beraber ders yapıyoruz"
    r = client.put(f"/api/jobs/{job.id}/cues",
                   json={"cues": [{"en": "Hello  everyone", "tr": long_tr}, {"en": "See ya", "tr": "Görüşürüz"}]})
    assert r.status_code == 200, r.text
    saved = store.cues(job)
    assert saved[0].start == 1.0 and saved[0].end == 3.0
    assert saved[0].en_lines == ["Hello everyone"]
    assert len(saved[0].tr_lines) >= 2  # 26 karakterlik satırlara bölündü
    body = r.json()
    assert body["cues"][1]["tr"] == "Görüşürüz"
    # çok uzun TR metni QA'ya takılmalı ve o satıra eşlenmeli
    assert body["cues"][0]["issues"]


def test_edit_cues_count_must_match(client, app, monkeypatch):
    _, job = _review_job(app, monkeypatch)
    r = client.put(f"/api/jobs/{job.id}/cues", json={"cues": [{"en": "a", "tr": "b"}]})
    assert r.status_code == 422


def test_render_enqueues(client, app, monkeypatch):
    _, job = _review_job(app, monkeypatch)
    r = client.post(f"/api/jobs/{job.id}/render")
    assert r.json()["status"] == "queued" and r.json()["phase"] == "render"


def test_download_whitelist(client, app, monkeypatch):
    store, job = _review_job(app, monkeypatch)
    assert client.get(f"/api/jobs/{job.id}/files/..%2Fjob.json").status_code == 404
    assert client.get(f"/api/jobs/{job.id}/files/mp4").status_code == 404  # henüz yok
    out = store.out_dir(job)
    out.mkdir(parents=True)
    (out / "klip.tr.srt").write_text("1\n", encoding="utf-8")
    r = client.get(f"/api/jobs/{job.id}/files/tr.srt")
    assert r.status_code == 200 and "klip.tr.srt" in r.headers["content-disposition"]


def test_config_for_job_drops_replacements_and_forces_auto(app):
    store = app.state.store
    job = store.create("local", "klip.mp4", 10, "Ayşe Yılmaz", False)
    cfg = store.config_for(job)
    assert cfg.transcribe.replacements == {}
    assert cfg.transcribe.prompt.startswith("Ayşe Yılmaz")
    assert cfg.render.target.mode == "auto"
    assert cfg.caption.enabled is False


def test_issues_by_cue():
    got = issues_by_cue(["#1 [   1.11-   1.95] süre 0.84s < 0.85s",
                         "#3 [   5.27-   6.65] TR okuma hızı 34.1 CPS > 20.0",
                         "atılan: bir şey"])
    assert got == {0: ["süre 0.84s < 0.85s"], 2: ["TR okuma hızı 34.1 CPS > 20.0"]}
