"""subpipe CLI.

Aşamalar sırayla çalışır ve her biri cache'lenir. Fingerprint zinciri:
audio -> transcribe -> segment -> translate -> ass -> render

Font boyutu değiştirdiğinde sadece ass + render çalışır; transkripsiyon ve
çeviri (para + dakikalar) atlanır.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, Optional

import typer
from dotenv import find_dotenv, load_dotenv

# Windows konsolu varsayılan olarak cp1254/cp857 kullanıyor ve Türkçe
# karakterlerde (ı, ş, ğ) UnicodeEncodeError atıyor. UTF-8'e sabitle.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from . import qa as qa_mod
from .cache import Stage, file_hash, workdir
from .cache import fingerprint as fp_of
from .config import Config, load_config
from .models import (BilingualCue, CaptionDoc, SegmentDoc, TranscriptDoc,
                     TranslateDoc, VideoMeta, Word)
from .stages import ass as ass_mod
from .stages import caption as caption_mod
from .stages import audio as audio_mod
from .stages import render as render_mod
from .stages import segment as segment_mod
from .stages import translate as translate_mod

app = typer.Typer(add_completion=False, help="Video -> iki dilli (EN+TR) hardsub MP4")

ORDER = ["audio", "transcribe", "segment", "translate", "caption", "ass", "render"]

# Aşama mantığı değiştiğinde ilgili sayıyı ARTIR. Fingerprint sadece girdileri ve
# config'i kapsıyor; kod değişikliğini görmez. Örnek: probe() rotasyon düzeltmesi
# eklendiğinde video ve config aynı kaldığı için eski (yanlış) meta.json cache'te
# kalıyordu. Sürüm fingerprint'e girdiği için artırmak cache'i geçersiz kılar.
STAGE_VERSION = {
    "audio": 2,      # v2: Display Matrix rotasyonuna göre en/boy takası
    "transcribe": 4,  # v4: cok kelimeli replacements ("50 minutes" -> "15 minutes")
    "segment": 8,    # v8: CPS durmasi ileriye bakabiliyor; nokta yoksa duraklama+buyuk harf cumle sonu; isim bolunmuyor
    "translate": 3,  # v3: TR dagitimi ozel ismi ("Fatih | Efe") bolmuyor
    "caption": 1,
    "ass": 4,        # v4: PlayRes kaynağın değil HEDEFİN boyutu (render.target)
}


# (aşama, mesaj, seviye) — seviye: info | skip | warn | ok
LogFn = Callable[[str, str, str], None]

_COLORS = {"skip": typer.colors.BRIGHT_BLACK, "warn": typer.colors.YELLOW,
           "ok": typer.colors.GREEN}


def console_log(stage: str, msg: str, level: str = "info") -> None:
    text = f"[{stage}] {msg}" if stage else msg
    if level in _COLORS:
        typer.secho(text, fg=_COLORS[level])
    else:
        typer.echo(text)


def run_pipeline(
    video: Path,
    cfg: Config,
    upto: str = "render",
    force: Optional[str] = None,
    preview: bool = False,
    out_dir: Path = Path("out"),
    log: LogFn = console_log,
    stem: Optional[str] = None,
) -> None:
    """Pipeline'ı `upto` aşamasına kadar çalıştır.

    `out_dir`/`stem`/`log` web arayüzü için: her iş kendi klasörüne yazar,
    ilerlemeyi kendi log'una toplar. CLI varsayılanları eski davranışın aynısı.
    """
    if not video.exists():
        raise typer.BadParameter(f"Video bulunamadı: {video}")

    wd = workdir(video)
    stop = ORDER.index(upto)
    force_from = ORDER.index(force) if force else len(ORDER)
    stem = stem or video.stem

    def _echo(stage: str, msg: str) -> None:
        log(stage, msg, "info")

    def _skip(stage: str) -> None:
        log(stage, "cache'ten alındı (atlandı)", "skip")

    def stale(name: str) -> bool:
        return ORDER.index(name) >= force_from

    # ---- 1. audio -------------------------------------------------------
    st_audio = Stage(wd, "audio", "wav")
    st_meta = Stage(wd, "meta")
    fp_audio = fp_of(STAGE_VERSION["audio"], file_hash(video), cfg.audio.model_dump())
    if st_audio.is_fresh(fp_audio) and st_meta.out.exists() and not stale("audio"):
        _skip("audio")
        meta = VideoMeta.model_validate(st_meta.read_json())
    else:
        _echo("audio", "ses çıkarılıyor + ffprobe")
        meta = audio_mod.probe(video)
        audio_mod.extract_audio(video, st_audio.out, cfg)
        st_audio.commit(fp_audio)
        st_meta.write_json(meta, fp_audio)
        _echo("audio", f"{meta.width}x{meta.height} @ {meta.fps}fps, {meta.duration:.1f}s")
    cfg = resolve_target(cfg, meta)
    if stop == 0:
        return

    # ---- 2. transcribe --------------------------------------------------
    st_tr = Stage(wd, "transcript")
    fp_tr = fp_of(STAGE_VERSION["transcribe"], fp_audio, cfg.transcribe.model_dump(), cfg.source_language)
    if st_tr.is_fresh(fp_tr) and not stale("transcribe"):
        _skip("transcribe")
        doc = TranscriptDoc.model_validate(st_tr.read_json())
        words = doc.words
    else:
        _echo("transcribe", f"fal.ai {cfg.transcribe.model} (chunk_level={cfg.transcribe.chunk_level})")
        words = transcribe_mod_call(st_audio.out, cfg, wd)
        st_tr.write_json(TranscriptDoc(words=words, meta=meta), fp_tr)
        _echo("transcribe", f"{len(words)} kelime")
    if stop == 1:
        return

    # ---- 3. segment -----------------------------------------------------
    st_seg = Stage(wd, "segment")
    fp_seg = fp_of(STAGE_VERSION["segment"], fp_tr, cfg.cues.model_dump(), cfg.hallucination.model_dump())
    if st_seg.is_fresh(fp_seg) and not stale("segment"):
        _skip("segment")
        seg = SegmentDoc.model_validate(st_seg.read_json())
    else:
        _echo("segment", "yeniden segmentasyon")
        seg = segment_mod.segment(words, meta, cfg)
        st_seg.write_json(seg, fp_seg)
        _echo("segment", f"{len(seg.sentences)} cümle -> {len(seg.cues)} cue, "
                         f"{len(seg.dropped)} halüsinasyon atıldı")
    if stop == 2:
        return

    # ---- 4. translate ---------------------------------------------------
    st_tx = Stage(wd, "translate")
    fp_tx = fp_of(STAGE_VERSION["translate"], fp_seg, cfg.translate.model_dump(), cfg.target_language)
    if st_tx.is_fresh(fp_tx) and not stale("translate"):
        _skip("translate")
        bi = TranslateDoc.model_validate(st_tx.read_json()).cues
    else:
        _echo("translate", f"{cfg.translate.model} ile {len(seg.sentences)} cümle")
        translations = translate_mod.translate_sentences(seg.sentences, cfg)
        bi = translate_mod.build_bilingual(seg.cues, seg.sentences, translations, cfg)
        st_tx.write_json(TranslateDoc(cues=bi), fp_tx)
        _echo("translate", f"{len(bi)} iki dilli cue")
    if stop == 3:
        return

    # ---- 5. caption -----------------------------------------------------
    st_cap = Stage(wd, "caption")
    fp_cap = fp_of(STAGE_VERSION["caption"], fp_tx, cfg.caption.model_dump(),
                   cfg.translate.video_context)
    if not cfg.caption.enabled:
        log("caption", "kapalı (caption.enabled: false)", "skip")
    elif st_cap.is_fresh(fp_cap) and not stale("caption"):
        _skip("caption")
        cap = CaptionDoc.model_validate(st_cap.read_json())
        _write_caption(cap, stem, out_dir)
    else:
        _echo("caption", f"{cfg.caption.model} ile post metni")
        try:
            cap = caption_mod.generate(bi, cfg)
            st_cap.write_json(cap, fp_cap)
            path = _write_caption(cap, stem, out_dir)
            _echo("caption", f"{len(cap.hashtags)} etiket -> {path}")
        except Exception as exc:
            # Caption yan çıktı; video teslimatını bloklamasın
            log("caption", f"uyarı: caption üretilemedi ({exc}). Video render'ı devam ediyor.",
                "warn")
    if stop == 4:
        return

    # ---- 6-7. ass + QA + render -----------------------------------------
    st_ass = Stage(wd, "subs", "ass")
    fp_ass = fp_of(STAGE_VERSION["ass"], fp_tx, cfg.style.model_dump(), cfg.primary_language,
                   cfg.render.target.model_dump(), *cfg.render.target.dims(meta.width, meta.height))
    fresh = st_ass.is_fresh(fp_ass) and not stale("ass")
    burn(video, bi, seg.dropped, meta, cfg, st_ass.out, out_dir, stem, log,
         render=stop >= 6, preview=preview, write_ass=not fresh, qa_path=wd / "qa.md")
    if not fresh:
        st_ass.commit(fp_ass)


def resolve_target(cfg: Config, meta: VideoMeta) -> Config:
    """`render.target.mode: auto`'yu kaynağın boyutuna göre crop/pad'e çevir."""
    target = cfg.render.target.resolve(meta.width, meta.height)
    if target is cfg.render.target:
        return cfg
    render = cfg.render.model_copy(update={"target": target})
    return cfg.model_copy(update={"render": render})


def burn(
    video: Path,
    cues: list[BilingualCue],
    dropped: list,
    meta: VideoMeta,
    cfg: Config,
    ass_path: Path,
    out_dir: Path,
    stem: str,
    log: LogFn = console_log,
    render: bool = True,
    preview: bool = False,
    write_ass: bool = True,
    qa_path: Optional[Path] = None,
) -> list[str]:
    """ASS + SRT/VTT yaz, QA'yı çalıştır, istenirse videoya yak.

    Web arayüzü elle düzenlenmiş cue'larla doğrudan bunu çağırıyor; bu yüzden
    cache'ten bağımsız. `ass_path`'in klasörü render'ın çalışma dizini olur
    (fontlar oraya kopyalanır). QA ihlallerini döndürür.
    """
    cfg = resolve_target(cfg, meta)
    # ASS kaynağın DEĞİL çıktının boyutlarına göre üretilir: render zinciri
    # kırpma/ölçekleme yapıyorsa (render.target) altyazı o kareye yanacak.
    # Kaynak boyutuyla üretilseydi punto ve kenar boşlukları yanlış ölçekte
    # kalır, kırpma da yanmış metni kenarlardan keserdi.
    hedef_w, hedef_h = cfg.render.target.dims(meta.width, meta.height)
    cikti_meta = meta.model_copy(update={"width": hedef_w, "height": hedef_h})

    if write_ass:
        log("ass", f"ASS + SRT/VTT (PlayRes {hedef_w}x{hedef_h}, {cfg.render.target.mode})", "info")
        for w in ass_mod.check_line_width(cikti_meta, cfg):
            log("ass", f"uyarı: {w}", "warn")
        ass_path.parent.mkdir(parents=True, exist_ok=True)
        ass_mod.write_all(cues, cikti_meta, cfg, ass_path, out_dir, stem)
    else:
        log("ass", "cache'ten alındı (atlandı)", "skip")

    # QA her zaman çalışır — ucuz ve render'dan önce görülmeli
    issues = qa_mod.check(cues, dropped, cfg)
    if qa_path is not None:
        qa_path.write_text(qa_mod.report(cues, dropped, cfg), encoding="utf-8")
    where = f" — rapor: {qa_path}" if qa_path is not None else ""
    log("qa", f"{len(issues)} ihlal{where}", "warn" if issues else "ok")
    if not render:
        return issues

    suffix = "_preview" if preview else "_sub"
    out_path = out_dir / f"{stem}{suffix}.mp4"
    mode = f"önizleme ({cfg.render.preview_seconds}s)" if preview else "final"
    log("render", f"{mode} -> {out_path}", "info")
    render_mod.render(video, ass_path, out_path, cfg, preview=preview)
    log("render", f"tamam: {out_path}", "ok")
    return issues


def _write_caption(cap: CaptionDoc, stem: str, out_dir: Path = Path("out")) -> Path:
    out = out_dir / f"{stem}.caption.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(caption_mod.to_markdown(cap), encoding="utf-8", newline="\n")
    return out


def transcribe_mod_call(audio_path: Path, cfg: Config, wd: Path) -> list[Word]:
    from .stages import transcribe as transcribe_mod

    return transcribe_mod.transcribe(audio_path, cfg, raw_dump=wd / "asr_raw.json")


# --------------------------------------------------------------------------
# Komutlar
# --------------------------------------------------------------------------

VideoArg = typer.Argument(..., help="Girdi video dosyası")
ConfigOpt = typer.Option("config.yaml", "--config", "-c", help="Yapılandırma dosyası")
ForceOpt = typer.Option(None, "--force", "-f", help=f"Bu aşamadan itibaren cache'i yok say: {ORDER}")


LOCAL_CONFIG = Path("config.local.yaml")


def _resolve_config(config: Path) -> Path:
    """config.yaml repo şablonu; config.local.yaml senin çalışma kopyan.

    Yerel dosya varsa ve kullanıcı açıkça bir config vermediyse onu kullan.
    Böylece videoya özel ayarlar (özel isimler, sözlük) repoya sızmıyor —
    config.local.yaml gitignore'da.
    """
    if config == Path("config.yaml") and LOCAL_CONFIG.exists():
        return LOCAL_CONFIG
    return config


def _load(config: Path) -> Config:
    config = _resolve_config(config)
    # usecwd=True olmadan python-dotenv .env'i ÇAĞIRAN DOSYANIN dizininden
    # yukarı doğru arar (yani site-packages'tan) — kullanıcının çalıştığı
    # dizinden değil. Editable kurulumda tesadüfen çalışır, normal kurulumda
    # çalışmaz.
    load_dotenv(find_dotenv(usecwd=True))
    return load_config(config)


@app.command()
def run(
    video: Path = VideoArg,
    config: Path = ConfigOpt,
    force: Optional[str] = ForceOpt,
    preview: bool = typer.Option(False, "--preview", help="İlk N saniye, NVENC ile hızlı render"),
):
    """Tüm pipeline'ı çalıştır."""
    run_pipeline(video, _load(config), "render", force, preview)


@app.command()
def transcribe(video: Path = VideoArg, config: Path = ConfigOpt, force: Optional[str] = ForceOpt):
    """Sadece ses çıkarma + ASR transkripsiyonu."""
    run_pipeline(video, _load(config), "transcribe", force)


@app.command()
def segment(video: Path = VideoArg, config: Path = ConfigOpt, force: Optional[str] = ForceOpt):
    """Transkripti altyazı cue'larına böl."""
    run_pipeline(video, _load(config), "segment", force)


@app.command()
def translate(video: Path = VideoArg, config: Path = ConfigOpt, force: Optional[str] = ForceOpt):
    """Cümleleri Türkçeye çevir."""
    run_pipeline(video, _load(config), "translate", force)


@app.command()
def caption(video: Path = VideoArg, config: Path = ConfigOpt, force: Optional[str] = ForceOpt):
    """Instagram post metnini (caption) üret."""
    run_pipeline(video, _load(config), "caption", force)


@app.command()
def build(video: Path = VideoArg, config: Path = ConfigOpt, force: Optional[str] = ForceOpt):
    """ASS + SRT/VTT üret ve QA raporu çıkar."""
    run_pipeline(video, _load(config), "ass", force)


@app.command()
def render(
    video: Path = VideoArg,
    config: Path = ConfigOpt,
    preview: bool = typer.Option(False, "--preview"),
):
    """Altyazıyı videoya yak."""
    run_pipeline(video, _load(config), "render", None, preview)


@app.command()
def qa(video: Path = VideoArg, config: Path = ConfigOpt):
    """QA raporunu ekrana yazdır."""
    cfg = _load(config)
    wd = workdir(video)
    st = Stage(wd, "translate")
    st_seg = Stage(wd, "segment")
    if not st.out.exists():
        raise typer.BadParameter("Önce `translate` aşamasını çalıştır.")
    cues = [BilingualCue.model_validate(c) for c in st.read_json()["cues"]]
    dropped = SegmentDoc.model_validate(st_seg.read_json()).dropped if st_seg.out.exists() else []
    typer.echo(qa_mod.report(cues, dropped, cfg))


if __name__ == "__main__":
    app()
