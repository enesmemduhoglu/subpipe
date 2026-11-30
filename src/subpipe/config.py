"""config.yaml şeması ve yükleyici."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar, Literal

import yaml
from pydantic import BaseModel, Field


class AudioConfig(BaseModel):
    sample_rate: int = 16000
    channels: int = 1


class TranscribeConfig(BaseModel):
    model: str = "fal-ai/whisper"
    chunk_level: str = "word"
    version: str = "3"
    # Whisper'a özel isim / terim ipucu. Yanlış duymayı azaltır ama GARANTİ DEĞİL —
    # aynı ismin bir geçişini düzeltip diğerini kaçırabiliyor.
    prompt: str = ""
    # Transkripsiyon sonrası deterministik düzeltme. prompt'un kaçırdığı özel
    # isimler için: {"Ayşeyilmaz": "Ayşe Yılmaz"}. Kelime sınırı ile eşleşir.
    replacements: dict[str, str] = Field(default_factory=dict)


class CueConfig(BaseModel):
    max_chars_per_line: int = 26
    max_lines: int = 2
    min_duration: float = 0.85
    max_duration: float = 7.0
    max_cps_en: float = 20.0
    max_cps_tr: float = 20.0
    min_gap: float = 0.08
    sentence_pause: float = 0.6

    @property
    def capacity(self) -> int:
        """Tek cue'ya sığan maksimum karakter."""
        return self.max_chars_per_line * self.max_lines


class HallucinationConfig(BaseModel):
    patterns: list[str] = Field(default_factory=list)
    max_repeats: int = 3
    long_short_duration: float = 8.0
    long_short_words: int = 5


class TranslateConfig(BaseModel):
    model: str = "claude-opus-5"
    max_tokens: int = 16000
    batch_size: int = 40
    context_window: int = 3
    video_context: str = ""
    tone: str = ""
    glossary: dict[str, str] = Field(default_factory=dict)


class CaptionConfig(BaseModel):
    """Instagram post metni üretimi. Kapatmak için enabled: false."""

    enabled: bool = True
    model: str = "claude-opus-5"
    max_tokens: int = 4000
    hashtag_count: int = 12
    # Sayfaya özel ek talimat (marka sesi, tekrarlanan CTA vb.)
    extra: str = ""


class LangStyle(BaseModel):
    fontsize: int
    primary_colour: str = "&H00FFFFFF"
    outline_colour: str = "&H00000000"
    bold: int = 0
    outline: float = 3.0
    shadow: float = 1.0


class StyleConfig(BaseModel):
    font_name: str = "Arial"
    # Varsayılanlar config.yaml'daki ile aynı hizada: TR vurgulu (beyaz/kalın),
    # EN destek satırı (altın sarısı, daha küçük).
    tr: LangStyle = LangStyle(fontsize=74, bold=1, outline=4.5, shadow=2.0)
    en: LangStyle = LangStyle(fontsize=56, primary_colour="&H00A0E0FF", outline=3.5)
    margin_l: int = 80
    margin_r: int = 80
    margin_v: int = 380
    # İki dil arasındaki dikey boşluk. Boş bir satır olarak eklenir, yüksekliği
    # bu punto kadar olur. 0 = boşluk yok (satırlar bitişik).
    gap: int = 48
    # Cue giriş/çıkış yumuşatma (milisaniye). 0 = kapalı, altyazı sert geçer.
    fade_in: int = 130
    fade_out: int = 130
    # Aşağıdaki punto ve kenar boşlukları bu yükseklikteki videoya göre
    # kalibre edildi. Farklı çözünürlükte otomatik ölçeklenir — 1080x1920
    # için yazılan değerler 720x1280'de de aynı görünür.
    reference_height: int = 1920

    def scaled(self, video_height: int) -> "StyleConfig":
        f = video_height / self.reference_height
        if abs(f - 1.0) < 1e-6:
            return self

        def lang(s: LangStyle) -> LangStyle:
            return s.model_copy(
                update={
                    "fontsize": max(8, round(s.fontsize * f)),
                    "outline": round(s.outline * f, 2),
                    "shadow": round(s.shadow * f, 2),
                }
            )

        return self.model_copy(
            update={
                "en": lang(self.en),
                "tr": lang(self.tr),
                "margin_l": max(0, round(self.margin_l * f)),
                "margin_r": max(0, round(self.margin_r * f)),
                "margin_v": max(0, round(self.margin_v * f)),
                "gap": max(0, round(self.gap * f)) if self.gap else 0,
            }
        )


class TargetConfig(BaseModel):
    """Çıktı geometrisi. `mode: none` = kaynak neyse o (varsayılan, eski davranış).

    Neden gerekti: pipeline bugüne kadar kaynağın en-boyuna hiç dokunmuyordu ve
    "9:16" yalnızca `cues`/`style` varsayılanlarının kalibre edildiği bir
    varsayımdı. Telefondan gelen 3:4 (1440x1920) bir kayıt aynen çıkıyor, Reels
    oynatıcısı da onu kutulayarak gösteriyordu.

    `crop` kaynağı hedef en-boya MERKEZDEN kırpar, `pad` siyah bantla doldurur.
    Konuşan kafa için doğru varsayılan kırpmak; kadrajın kenarı önemliyse `pad`.
    """

    # auto: kaynağın en/boyuna göre crop ya da pad seç (bkz. resolve)
    mode: Literal["none", "crop", "pad", "auto"] = "none"
    width: int = 1080
    height: int = 1920
    # Bit hızı: telefon kaydı 17 Mbps olabiliyor ve 33 sn'lik klip 70MB'a
    # çıkıyor. Instagram zaten yeniden kodluyor; bu bant gözle görülür kayıp
    # vermeden dosyayı ~5 kat küçültüyor.
    video_bitrate: str = "8M"
    maxrate: str = "10M"
    bufsize: str = "16M"

    # Kırpma kaynak genişliğinin en az bu kadarını koruyorsa crop, yoksa pad.
    # 3:4 telefon kaydı 9:16'ya kırpılınca %75'i kalıyor (konuşan kafa için iyi);
    # 16:9 yatay kayıtta %32 kalıyor ve kenardaki insanlar ikiye bölünüyor.
    AUTO_MIN_KEEP: ClassVar[float] = 0.6

    def resolve(self, src_w: int, src_h: int) -> "TargetConfig":
        """`auto` modunu kaynağa göre somut bir moda çevir; diğerleri aynen döner."""
        if self.mode != "auto":
            return self
        if src_w <= 0 or src_h <= 0:
            return self.model_copy(update={"mode": "pad"})
        keep = (self.width / self.height) / (src_w / src_h)
        return self.model_copy(update={"mode": "crop" if keep >= self.AUTO_MIN_KEEP else "pad"})

    def dims(self, src_w: int, src_h: int) -> tuple[int, int]:
        """Çıktının gerçek en/boyu. `none` modunda kaynağınki."""
        if self.mode == "none":
            return src_w, src_h
        return self.width, self.height

    def filter_chain(self) -> str | None:
        """`subtitles=`ten ÖNCE gelecek geometri filtresi.

        Sıra kritik: ASS punto ve kenar boşlukları hedef yüksekliğe göre
        ölçekleniyor (`StyleConfig.scaled`). Kırpma yakmadan SONRA yapılsaydı
        yanmış altyazı kenarlardan kesilirdi.
        """
        if self.mode == "none":
            return None
        w, h = self.width, self.height
        if self.mode == "crop":
            # Hedef en-boyu koruyarak kaynaktan merkezdeki en büyük dikdörtgeni
            # al, sonra hedef çözünürlüğe ölçekle. `min(...)` kaynak zaten dar
            # olduğunda taşmayı önler.
            return (
                f"crop='min(iw,ih*{w}/{h})':'min(ih,iw*{h}/{w})',"
                f"scale={w}:{h}:flags=lanczos"
            )
        # pad: kaynağı hedefin içine sığdır, kalanı siyahla doldur
        return (
            f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black"
        )


class RenderConfig(BaseModel):
    crf: int = 18
    target: TargetConfig = Field(default_factory=TargetConfig)
    preset: str = "medium"
    preview_seconds: int = 60
    preview_encoder: str = "h264_nvenc"
    preview_cq: int = 23
    # Ses yükseklik normalizasyonu. Telefonla çekilen videolar genelde -24 LUFS
    # civarında çıkıyor; Instagram/TikTok ~-14 LUFS'a göre karıştırıldığı için
    # akışta "sesi yok" gibi duruluyor. Kapatırsan ses -c:a copy ile aynen geçer.
    normalize_audio: bool = True
    target_lufs: float = -14.0
    # True peak tavanı (dBTP). -1.5 platform kodlamalarında clipping'e karşı pay bırakır.
    target_peak: float = -1.5
    audio_bitrate: str = "192k"


class Config(BaseModel):
    source_language: str = "en"
    target_language: str = "tr"
    primary_language: str = "tr"
    audio: AudioConfig = AudioConfig()
    transcribe: TranscribeConfig = TranscribeConfig()
    cues: CueConfig = CueConfig()
    hallucination: HallucinationConfig = HallucinationConfig()
    translate: TranslateConfig = TranslateConfig()
    caption: CaptionConfig = CaptionConfig()
    style: StyleConfig = StyleConfig()
    render: RenderConfig = RenderConfig()


def _drop_nones(obj: object) -> object:
    """Tamamı yoruma alınmış YAML bölümleri None olarak gelir; onları at ki
    pydantic varsayılanları devreye girsin."""
    if isinstance(obj, dict):
        return {k: _drop_nones(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_drop_nones(v) for v in obj if v is not None]
    return obj


def load_config(path: Path | str = "config.yaml") -> Config:
    p = Path(path)
    if not p.exists():
        return Config()
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return Config.model_validate(_drop_nones(data))
