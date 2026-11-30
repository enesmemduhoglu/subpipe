# subpipe

İngilizce videoya **hem Türkçe hem İngilizce** altyazıyı otomatik ekleyip videoya yakan pipeline.
9:16 dikey (Reels / TikTok / Shorts) için ayarlı.

```
video → ses → fal.ai Whisper → yeniden segmentasyon → Claude çeviri → ASS → ffmpeg → MP4
```

Türkçe üstte beyaz ve kalın, İngilizce altta altın sarısı destek satırı olarak yakılır.
Her aşama cache'lenir, böylece stil denemeleri transkripsiyon/çeviri parasını tekrar ödetmez.

---

## Neden bir araç gerekiyor

Whisper'ı çağırıp çıktısını SRT'ye dökmek 20 satırlık bir iş. Sonuç ise kullanılamaz olur:

| Sorun | subpipe ne yapıyor |
|---|---|
| ASR segmentleri okuma için değil, tanıma için optimize | Kelime timestamp'lerinden altyazı kurallarına uyan cue'lar **yeniden kuruluyor** |
| Cue bazlı çeviri Türkçede bozuluyor (SOV vs SVO) | Cümle bazlı, bağlamlı çeviri; sonuç cue'lara **cümle sınırlarına oturtularak dağıtılıyor** |
| Sessizlikte "Thanks for watching" halüsinasyonu | Kalıp + tekrar + süre sezgisiyle **filtreleniyor**, QA raporunda listeleniyor |
| Telefon videosu -24 LUFS, platform -14 bekliyor | İki geçişli **EBU R128 normalizasyonu** |
| Telefon dikey videoyu yatay depolayıp döndürüyor | Display Matrix okunup **en/boy takas ediliyor** |
| Stil değiştirmek her seferinde baştan işlem | Aşama bazlı **fingerprint cache** |

---

## Kurulum

Gereksinimler: Python 3.11+, ffmpeg, bir fal.ai ve bir Anthropic API anahtarı.

```powershell
winget install --id Gyan.FFmpeg -e     # sonra YENİ terminal aç (PATH güncellenir)

git clone https://github.com/enesmemduhoglu/subpipe.git
cd subpipe
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .

copy .env.example .env                 # anahtarları doldur
```

`.env`:

```
FAL_KEY=...                 # https://fal.ai/dashboard/keys
ANTHROPIC_API_KEY=...       # https://console.anthropic.com/settings/keys
```

## Kullanım

```powershell
python -m subpipe run video.mp4              # tüm pipeline
python -m subpipe run video.mp4 --preview    # ilk 60 sn, NVENC ile hızlı
```

Çıktılar `out/` altına düşer:

| Dosya | |
|---|---|
| `video_sub.mp4` | altyazısı yakılmış, sesi normalize edilmiş final |
| `video.caption.md` | **Instagram post metni** — açıklama + hashtag + alt text |
| `video.tr.srt` / `video.en.srt` / `.vtt` | ayrı altyazı dosyaları |

### Aşamalar tek tek

```powershell
python -m subpipe transcribe video.mp4    # ses çıkarma + ASR
python -m subpipe segment   video.mp4     # cue'lara böl
python -m subpipe translate video.mp4     # Claude ile çevir
python -m subpipe caption   video.mp4     # Instagram post metni
python -m subpipe build     video.mp4     # ASS/SRT/VTT + QA raporu
python -m subpipe render    video.mp4     # videoya yak
python -m subpipe qa        video.mp4     # QA raporunu ekrana bas
```

`config.yaml`'da punto değiştirip `render` çalıştırırsan **sadece ASS yeniden üretilir** —
transkripsiyon ve çeviri cache'ten gelir. Cache'i yok saymak için `--force segment`.

### Önerilen akış

1. `build` — ASS ve QA raporu çıkar
2. `work/<hash>/qa.md`'ye bak: okuma hızı, satır uzunluğu, atılan halüsinasyonlar
3. Gerekirse `work/<hash>/subs.ass`'i Aegisub / Subtitle Edit ile elle düzelt
4. `render --preview` — telefonda kontrol et
5. `render` — final

## Web arayüzü (ekip için)

Küçük bir ekip videosunu kendisi yükleyip altyazılı MP4'ü indirebilsin diye
tek sayfalık bir arayüz var. Sunucu **bu bilgisayarda** çalışır, dışarıya
**Cloudflare Tunnel** ile açılır, giriş kontrolünü **Cloudflare Access** yapar.

```
Tarayıcı → Cloudflare Access → Tunnel → 127.0.0.1:8765 → subpipe
```

Akış: video + videodaki isimler → yükleme → transkripsiyon ve çeviri →
**kontrol tablosu** (EN/TR satırlar düzenlenebilir, QA uyarıları işaretli)
→ "Videoyu oluştur" → MP4 / SRT indir. "Kontrol etmeden direkt oluştur"
seçilirse tablo atlanır.

### Çalıştırma

```powershell
.\.venv\Scripts\pip install -e .[web]
.\scripts\serve.ps1
```

`http://127.0.0.1:8765` bu bilgisayardan girişsiz açılır.

- **Yükleme:** Cloudflare Free planı tek istekte 100 MB kabul ediyor. Telefon
  kaydı kolayca 500 MB+ olduğu için tarayıcı dosyayı 16 MB'lık parçalarla
  gönderir. Bağlantı koparsa aynı dosyayı tekrar seçince kaldığı yerden devam
  eder.
- **Kuyruk:** İşler sırayla, tek tek işlenir. 4K encode CPU'yu dolduruyor.
- **Cache:** Transkripsiyon ve çeviri cache'i CLI ile ortak (`work/`). Aynı
  video ikinci kez yüklenirse API'ye yeniden gidilmez.
- **İş başına ayar:** `config.local.yaml` temel alınır. Formdaki isimler
  `transcribe.prompt`'a eklenir, `render.target.mode` her zaman `auto` olur,
  `transcribe.replacements` **taşınmaz** (o kurallar eski videolara özel).

### Cloudflare kurulumu

1. **cloudflared:** `winget install --id Cloudflare.cloudflared -e`
2. **Tunnel:** Zero Trust → Networks → Tunnels → *Create a tunnel* →
   Cloudflared. Panelin verdiği `cloudflared.exe service install <token>`
   komutunu **yönetici** PowerShell'de çalıştır. Tünel Windows servisi olarak
   kurulur ve bilgisayar açılınca kendiliğinden başlar.
3. **Public hostname:** Aynı tünelde `altyazi.<domain>` → Service
   `HTTP` · `127.0.0.1:8765`.
4. **Access:** Zero Trust → Access → Applications → *Add an application* →
   Self-hosted → aynı hostname. Policy: *Allow* → Include → Emails → ekibin
   adresleri. Giriş yöntemi olarak One-time PIN yeterli.
5. **`.env`:** Uygulamanın *Overview* sekmesindeki **Application Audience
   (AUD) Tag**'i ve takım alan adını ekle, sonra sunucuyu yeniden başlat:

   ```
   CF_ACCESS_TEAM_DOMAIN=<takim-adin>.cloudflareaccess.com
   CF_ACCESS_AUD=<AUD tag>
   ```

> **5. adım zorunlu.** Tünelden gelen istekler (her zaman `Cf-Connecting-Ip`
> taşır) bu iki değer yoksa **503** ile reddedilir. Böylece Access kurulmadan
> açılan bir tünel API anahtarlarını herkese harcatamaz. E-posta, Access'in
> imzalı JWT'sinden (`Cf-Access-Jwt-Assertion`) doğrulanarak okunur; çıplak
> e-posta başlığına güvenilmez. Herkes yalnızca kendi işlerini görür.

### Ayarlar (`.env`)

| Değişken | Varsayılan | |
|---|---|---|
| `SUBPIPE_PORT` | `8765` | Sunucu yalnızca `127.0.0.1`'e bağlanır |
| `SUBPIPE_JOBS_DIR` | `jobs` | İş klasörleri (video, cue'lar, çıktılar) |
| `SUBPIPE_RETENTION_DAYS` | `7` | Bu kadar gün dokunulmayan iş silinir |
| `SUBPIPE_MAX_UPLOAD_MB` | `2048` | Dosya boyutu sınırı |
| `SUBPIPE_MAX_SECONDS` | `180` | Video süresi sınırı (API maliyeti için) |
| `SUBPIPE_CHUNK_MB` | `16` | Yükleme parçası (100 MB'tan küçük kalmalı) |

> **Bilgisayar uykuya geçerse site cevap vermez.** Ekip kullanırken güç
> ayarlarında uykuyu kapat. **Maliyet:** her yeni video bir fal.ai (Whisper)
> ve bir Claude çağrısı yapar; anahtarlar sunucuda durur, kullanıcı görmez.

---

## Nasıl çalışıyor

### Yeniden segmentasyon — `stages/segment.py`

Pipeline'ın en kritik modülü. Whisper'ın kendi segmentleri doğrudan ASS'e dökülürse
okunamayacak hızda geçen, cümle ortasından bölünmüş cue'lar çıkar. Burada kelime
timestamp'lerinden yeniden kuruluyor:

- satır başına 26 karakter, en fazla 2 satır
- 0.85–7.0 s süre, max 20 CPS
- bölme noktaları puanlanıyor: noktalama > uzun duraklama > bağlaç öncesi.
  Artikel, edat ve özne zamiri sonrası bölme cezalandırılıyor (`the |`, `today we |`)
- `Mr.` / `Dr.` / `vs.` gibi kısaltmalar cümle sonu sayılmıyor
- halüsinasyon filtresi: hosted ASR'de VAD düğmesi yok, bu yüzden burada
- bölme noktası seçilirken süre ve okuma hızı da hesaba katılıyor: virgülden
  bölmek doğru gelir ama "For example," gibi 0.4 sn'lik bir cue üretiyorsa
  okunmuyor. Yine de kısa kalan cue'lar aynı cümledeki komşusuna katılıyor
  (satır ve süre sınırlarını bozmuyorsa)

### Çeviri — `stages/translate.py`

Cue bazlı **çevirmiyoruz.** Türkçe SOV, İngilizce SVO — üç cue'ya yayılmış bir cümleyi
parça parça çevirmek anlamsız metin üretir.

Cue'lar `sentence_id` üzerinden tam cümleye toplanıyor, komşu cümleler salt-bağlam olarak
eklenip Claude'a batch halinde gönderiliyor (structured output → ID hizalaması garanti),
dönen Türkçe metin o cümlenin cue'larına dağıtılıyor.

Dağıtım karakter payını hedef alıyor ama körü körüne uymuyor: her hedefin
etrafındaki kelime sınırları puanlanıyor — cümle sonu ve yan cümle noktalaması
ödüllendiriliyor, belirteç/bağlaç sonrası ("o kadar |") ve ek öncesi
("ayırsa | bile") bölmeler cezalandırılıyor. Aksi halde teknik olarak doğru
oranda ama okunmaz parçalar çıkıyor ("Ne kadar verirsen o kadar | alırsın").

Zaman çizelgesinin sahibi İngilizce cue'ları — iki dil aynı anda ekranda olacağı için
ortak zaman çizelgesi şart.

Sistem promptu sabit ve `cache_control: ephemeral` ile cache'leniyor. `config.yaml`'daki
`video_context`, `tone` ve `glossary` çeviri kalitesini en çok etkileyen ayarlar.

### Caption — `stages/caption.py`

Transkript ve çeviri elde olduğu için post metnini de aynı bağlamdan üretiyoruz.
Çıktı `out/<video>.caption.md`: kanca + gövde + CTA, `caption.hashtag_count` kadar
etiket, ve erişilebilirlik için alt text. Videoda geçmeyen bilgi uydurmaması ve tek
bir CTA vermesi prompt'ta kısıtlanıyor.

Caption bir yan çıktı — üretimi başarısız olursa uyarı basılıp video render'ı devam
eder, pipeline durmaz. `caption.enabled: false` ile tamamen kapatılır.

### ASS — `stages/ass.py`

İki dil **tek Dialogue satırında**, inline stil reset (`{\rEN}`) ile. İki ayrı Dialogue +
`MarginV` hesabı yerine bu tercih edildi: satır sayısı değiştiğinde stack kaymıyor.

- `PlayResX/PlayResY` ffprobe'dan, **döndürme matrisi hesaba katılarak**
- `WrapStyle: 2` — libass'in otomatik sarması kapalı, satırları biz bölüyoruz
- `style.gap` — iki dil arası boşluk (ASS'de satır aralığı etiketi yok; araya boş satır
  konup yüksekliği `\fs` ile ayarlanıyor)
- `style.fade_in/out` — `\fad` ile yumuşak geçiş

Punto ve kenar boşlukları `style.reference_height`'e (1920) göre yazılıyor ve gerçek video
yüksekliğine otomatik ölçekleniyor.

> ⚠️ `WrapStyle: 2` sarma yapmadığı için **taşan satır kesilir.** Punto büyütürken
> `cues.max_chars_per_line` düşmeli — `ass` aşaması hesaplayıp uyarı basar.

### Render — `stages/render.py`

Windows tuzağı: `subtitles=` filtresi `C:\...` yolunu parse edemez (`:` filtre ayracı).
Mutlak yolu escape'lemek yerine ffmpeg ASS dosyasının dizininde çalıştırılıp **göreli**
dosya adı veriliyor; fontlar da oraya kopyalanıyor.

Final: `libx264 -crf 18 -preset medium`, `-movflags +faststart`. Önizleme NVENC ile.

**Ses normalizasyonu.** Telefon videoları genelde -24 LUFS civarında; Instagram/TikTok
~-14 LUFS'a göre karıştırdığı için akışta "sesi yok" gibi duyuluyor. İki geçişli
`loudnorm` kullanılıyor (ölçüm `work/<hash>/loudness.json`'a cache'lenir), tek geçişliden
daha doğru ve pompalamıyor. `render.normalize_audio: false` ile kapatılır.

---

## Yerel ayarlar — `config.local.yaml`

`config.yaml` repodaki **şablon**. Videoya özel ayarların (özel isimler, sözlük,
sayfaya has ton) repoya sızmaması için yanına `config.local.yaml` koy — varsa
otomatik olarak o kullanılır, `.gitignore`'da:

```powershell
copy config.yaml config.local.yaml
```

Tipik olarak burada değiştirdiklerin: `transcribe.prompt` ve `transcribe.replacements`
(videoda geçen isimler), `translate.glossary`, `caption.extra`.

## Font

Varsayılan **Arial** — her Windows'ta var, Türkçe ş ğ ı İ ö ü ç destekler, kutudan çıkar
çıkmaz çalışır. Daha iyisi için `.ttf` dosyasını `assets/fonts/` altına at ve
`style.font_name`'i değiştir (ör. `Montserrat SemiBold`).

> Font bulunamazsa libass **sessizce** başkasına düşer. `assets/fonts/` boşsa render
> uyarı basar — yine de önizlemeden gözle kontrol et.

## Çıktı en-boyu — `render.target`

Varsayılan olarak **kaynağın çözünürlüğü aynen korunur** (`mode: none`).
`cues` ve `style` varsayılanları 1080x1920'e göre kalibre; ama telefondan gelen
kayıt çoğu zaman 3:4 (1440x1920) ve 17 Mbps oluyor — Reels oynatıcısı onu
kutulayarak gösteriyor ve 33 saniyelik klip 70MB'a çıkıyor.

Tam ekran 9:16 ve öngörülebilir dosya boyutu için:

```yaml
render:
  target:
    mode: auto        # none | crop | pad | auto
    width: 1080
    height: 1920
    video_bitrate: 8M
    maxrate: 10M
```

- `crop` — hedef en-boyu koruyarak kaynaktan **merkezden** kırpar. Konuşan kafa
  için doğru varsayılan.
- `pad` — kaynağı hedefin içine sığdırır, kalanı siyahla doldurur. Kadrajın
  kenarı önemliyse.
- `auto` — kaynağa göre seçer: kırpma genişliğin en az %60'ını koruyorsa
  `crop` (3:4 telefon kaydı → %75), korumuyorsa `pad` (16:9 yatay ve kare
  kayıt). Web arayüzü her zaman bunu kullanır.
- `none` — hiçbir şey yapmaz (eski davranış, varsayılan).

Ölçülen fark (33 sn, 1440x1920 kaynak): **70MB → 33MB**, çıktı 1080x1920.
`target` doluyken kalite CRF ile değil bit hızıyla sürülür — amaç "kaynak ne
kadar zorsa o kadar büyük dosya" değil, öngörülebilir bir yükleme boyutu.

> **Altyazı hedef boyuta göre üretilir**, kaynağınkine göre değil: ASS'in
> `PlayRes`i, puntosu ve kenar boşlukları `target` dolduğunda hedefe göre
> ölçekleniyor ve geometri filtresi `subtitles=`ten **önce** çalışıyor. Ters
> sırada yanmış altyazı kırpmayla birlikte kenarlardan kesilirdi.

> `target`ı değiştirmek `cues.max_chars_per_line`'ı **otomatik ayarlamaz**.
> Genişlik ciddi daralıyorsa `build` çıktısındaki "satır taşabilir" uyarısına
> bakıp önerilen değeri uygula.

## Yatay (16:9) videoya geçmek

Punto otomatik ölçeklendiği için iki ayar yeter:

```yaml
cues:
  max_chars_per_line: 42     # yatayda satır daha geniş
style:
  margin_v: 60               # Reels UI yok, dibe yaklaş
```

---

## Sorun giderme

| Belirti | Sebep / çözüm |
|---|---|
| `ffmpeg bulunamadı` | winget kurulumundan sonra yeni terminal açmadın |
| `FAL_KEY tanımlı değil` | `.env` yok veya boş |
| `credit balance is too low` | Anthropic hesabında kredi yok |
| Transkript tek dev cue | `transcribe.model` `fal-ai/wizper` olmuş; `fal-ai/whisper` yap |
| Videoda ses çok kısık | Kaynak muhtemelen -24 LUFS. `render.normalize_audio: true` (varsayılan) |
| Altyazı yanlış boyutta / yerde | Döndürme matrisi: `ffprobe -show_entries stream_side_data=rotation` |
| Satır ekrandan taşıyor | `ass` aşamasının uyarısındaki `max_chars_per_line` değerini kullan |
| Satır sayısı `max_lines`'ı aşıyor | `max_chars_per_line`'ı 1–2 artır |
| Özel isimler yanlış | `transcribe.prompt`; yetmezse `transcribe.replacements` |
| Türkçe karakterler kutu | Font Türkçe desteklemiyor — Arial'a dön |
| Kod değişti, cache eski sonucu veriyor | `cli.py`'deki `STAGE_VERSION`'ı artır |

## Not

`fal-ai/wizper` **kullanma.** `chunk_level` için sadece `"segment"` kabul ediyor ve
pratikte tüm videoyu tek chunk olarak döndürüyor — altyazı için kullanılamaz. Kelime
seviyesi timestamp veren endpoint `fal-ai/whisper`.

## Lisans

MIT
