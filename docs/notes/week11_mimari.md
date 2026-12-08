# Hafta 11 Mimarisi

## Chaos düzeneği (`chaos/`)
```
runner ──SDK──> api ──> postgres <── publisher ──> redis
                                         │
                     worker ×2 ──> toxiproxy ──> postgres / redis / mock-llm
                        └── /sandbox (paylaşılan): payments.log, emails.log
```
Ayrı Compose projesi `replay-chaos`; geliştirme verisine dokunmaz.

| Dosya | İş |
|---|---|
| `compose.yaml`, `toxiproxy.json` | Yığın |
| `run.py` | Yük, sırayla hatalar, bekleme, rapor |
| `checks.py` | Invariant kontrolleri |
| `last-run.txt` | Son tam koşunun çıktısı |

## Sonuç (son tam koşu)
269 run kabul edildi, 2 istek reddedildi (Postgres kapalıyken), 264 başarılı,
5'i insan bekliyor, 12 devralma, 54 retry, 7 kontrolün 7'si geçti.

5 bekleyen run'ın nedeni: e-posta gönderilirken worker öldü. Önceki koşuda
baktım: bu durumdaki 5 çağrının 5'inde de e-posta **gerçekten gitmişti**.
Sistem tekrar göndermek yerine sormakla doğru yaptı.

## Beni şaşırtan (günlük sorusu)
Chaos'ta motorun bozuk bir davranışı çıkmadı; yanıltan şey **log**du. typer'ın
kutulu traceback'i hatanın etrafındaki kaynak satırlarını da basıyor ve
`raise RuntimeError("generator didn't yield")` satırı gerçek hata sanılıyor.
Gerçek hata en alttaki `OperationalError`'dı. Kutulu çıktı kapatıldı.

Bu senin cevabın olmak zorunda değil: demoyu kendin izleyip yaz.

## Bu hafta ayarlanan iki süre
Chaos'ta lease 10 sn, ölü consumer'ın mesajını devralma 15 sn (varsayılan 30 ve
60). Yeni ayar: `REPLAY_CLAIM_IDLE_SECONDS`. Sweeper'ın 60 sn'si sabit.

## SDK (`sdk/`)
```
CLI ─┐
örnek ├─> ReplayClient ──HTTP──> api            (REPLAY_API_URL)
agent ┘                └─ASGI──> aynı process'teki api   (yoksa)
```

## Panel (`panel/`)
`/panel`, `/panel/runs/{id}`, `/panel/diff?old=&new=`. API ile aynı sunucuda.

## Demo videosu (senin yapacağın)
1. Terminal ve tarayıcıyı yan yana aç.
2. **Ekran Alıntısı Aracı**'nı aç, **video kamera** simgesine geç, **+ Yeni** ile
   **iki pencereyi birden kapsayan** alanı seçip **Başlat**'a bas. Xbox Game Bar
   (`Win+Alt+R`) kullanma: yalnız tek pencereyi kaydeder, terminaldeki öldürmeler
   ve `PASS` satırları görünmez.
3. Terminalde:
   ```powershell
   uv run python chaos/run.py --only worker --only redis --only llm --keep
   ```
4. "load:" satırı görününce tarayıcıda `http://127.0.0.1:18000/panel` aç; liste
   3 saniyede bir yenilenir.
5. Yedi `PASS` görününce kaydı durdur (yaklaşık 2-3 dk).
6. Temizlik: `docker compose -f chaos/compose.yaml down -v`

## Kendin dene
```powershell
uv run python chaos/run.py --only worker
uv run uvicorn replay.main:app --port 8000      # sonra http://localhost:8000/panel
```
Örnek agent için komutlar `examples/issue_triage/agent.py` başındaki notta
(PowerShell'de `&` yerine ayrı terminaller; önce
`$env:REPLAY_MCP_CONFIG = "examples/issue_triage/mcp.yaml"`).
