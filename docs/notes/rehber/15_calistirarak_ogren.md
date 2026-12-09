# Rehber 15: Çalıştırarak öğren (laboratuvar)

Rehberin diğer bölümleri kodu okutur. Bu bölüm sistemi **çalıştırıp
gözlemleyerek** anlatır. Her lab'ın sonunda "bundan ne anlamalısın?" kısmı var;
cevabı kendin söyleyebilene kadar o lab'ı bitmiş sayma.

Kapsam: Hafta 5 sonu. Komutlar Windows PowerShell için.

## 0. Hazırlık

### Docker ve servisler

Docker Desktop açık olmalı. Proje klasöründe:

```powershell
docker compose --profile core --profile queue --profile ai up -d --build
docker ps        # replay-postgres, replay-redis, replay-mock-llm çalışıyor olmalı
uv run replay db migrate
```

`migrate` çıktısı `Applied: nothing to do` ise tablolar zaten var.

### İki kısayol (her terminalde bir kez)

```powershell
function Invoke-Sql { docker exec replay-postgres psql -U replay -d replay -c $args[0] }
function Invoke-Redis { docker exec replay-redis redis-cli @args }
```

Örnek: `Invoke-Sql "SELECT count(*) FROM runs"`, `Invoke-Redis XLEN replay:runs`.

### Terminal düzeni

| Terminal | Ne çalışacak? |
|---|---|
| T1 | publisher |
| T2 | worker A |
| T3 | worker B |
| T4 | komutlar, SQL, Redis (sen buradasın) |

### Eski bozuk run'lar hakkında

Dev veritabanında Hafta 3'ten kalma bozuk run'lar var. Hafta 5 migration'ından
sonra ilk worker onları bir kez `... is unreadable; moved to the DLQ` diye
loglayıp **dead letter queue**'ya taşır. `uv run replay dlq list` ile görürsün.

---

## Lab 1: Veritabanını tanı

```powershell
Invoke-Sql "\dt"
Invoke-Sql "\d events"
Invoke-Sql "\d leases"
Invoke-Sql "SELECT * FROM schema_migrations"
```

**Gözle:** 9 tablo + `schema_migrations`. `events` için primary key
`(run_id, seq)`, `events_no_update_delete` trigger'ı. `schema_migrations`'ta
6 dosya adı.

**Anlaman gereken:** Migration aracı hangi dosyayı uyguladığını bu tabloda
tutuyor (Bölüm 02). Trigger event log'u veritabanı seviyesinde koruyor.

---

## Lab 2: Tek run, kuyruksuz (sadece Postgres)

T1, T2, T3 boş kalsın (publisher ve worker çalışmasın).

```powershell
$id = uv run replay runs create "merhaba" --model single_tool
$id
Invoke-Sql "SELECT status, last_seq FROM runs WHERE id = '$id'"
Invoke-Sql "SELECT seq, type FROM events WHERE run_id = '$id' ORDER BY seq"
Invoke-Sql "SELECT id, payload, published_at FROM outbox ORDER BY id DESC LIMIT 1"
```

**Gözle:** `pending`, `last_seq = 1`, tek event (`RunCreated`), bir outbox
satırı ve `published_at` boş.

**Anlaman gereken:** Üç yazma (`runs`, `events`, `outbox`) **tek
transaction**'da yapıldı (`create_run`). Mesaj henüz Redis'e gitmedi;
sadece "gidecek" diye bekliyor.

Şimdi Redis'siz çalıştır:

```powershell
uv run replay worker --once
uv run replay events $id
uv run replay runs show $id
Invoke-Sql "SELECT step_no, status, attempts FROM steps WHERE run_id = '$id'"
Invoke-Sql "SELECT upto_seq, state_version FROM snapshots WHERE run_id = '$id'"
Invoke-Sql "SELECT worker_id, fencing_token, expires_at FROM leases WHERE run_id = '$id'"
```

**Gözle:**

- 13 event: `RunCreated`, `RunStarted`, 1. adım (`StepStarted`,
  `LlmRequested`, `LlmResponded`, `ToolRequested`, `ToolResulted`,
  `StepCompleted`), 2. adım (`StepStarted`, `LlmRequested`, `LlmResponded`,
  `StepCompleted`), `RunSucceeded`
- 2 adım `completed`, `attempts = 1`
- 1 snapshot, `upto_seq = 10`
- 1 lease satırı: `fencing_token = 1`, `expires_at` worker'ın bitirdiği an
  (lease silinmedi, süresi "şimdi" yapıldı)

**Anlaman gereken:**

- Event'leri tek tek `RunState`'e uygula (Bölüm 04). Örneğin `LlmResponded`
  sonrası `pending_calls` dolu, `ToolResulted` sonrası boş.
- `runs show` durumu event'lerden **fold ederek** gösteriyor.
- Snapshot neden 10'da? (`seq % 10 == 0`)
- `release` satırı silmiyor, token sayacı korunuyor (Bölüm 09).
- Outbox satırı hâlâ `published_at` boş! `--once` modu outbox'ı hiç
  kullanmadı. Bu mesaj Lab 3'te gönderilecek ve **zaten bitmiş** bir run'ı
  duyuracak. Ne olacağını önceden tahmin et.

---

## Lab 3: Tam akış (publisher + 2 worker)

```powershell
# T1
uv run replay publisher
# T2
uv run replay worker
# T3
uv run replay worker
```

Her worker ilk satırda `Worker <makine>-<pid> started` yazar. PID'leri not et.

**Hemen gözle:** Lab 2'deki outbox satırı gönderildi. Bir worker mesajı
aldı, run zaten `succeeded` olduğu için **hiçbir şey yapmadan** onayladı
(`Outcome.DONE`, log basmaz).

```powershell
Invoke-Sql "SELECT id, published_at FROM outbox ORDER BY id DESC LIMIT 3"
```

Şimdi 5 run oluştur:

```powershell
1..5 | ForEach-Object { uv run replay runs create "deneme $_" --model single_tool }
uv run replay runs list --limit 6
```

**Gözle:** T2 ve T3'te `Working on run ...` ve `Run ... is succeeded`
satırları. Run'lar iki worker'a dağıldı. Sonra:

```powershell
Invoke-Sql "SELECT worker_id, count(*) FROM leases GROUP BY worker_id"
Invoke-Redis XLEN replay:runs
Invoke-Redis XINFO GROUPS replay:runs
Invoke-Redis XINFO CONSUMERS replay:runs workers
Invoke-Redis XPENDING replay:runs workers
Invoke-Redis XRANGE replay:runs - + COUNT 3
```

**Anlaman gereken:**

- `leases.worker_id` hangi run'ı hangi worker'ın işlediğini gösteriyor.
- Consumer group: her mesaj tek bir worker'a gitti.
- `XPENDING` toplamı 0 olmalı: her mesaj `XACK` edildi.
- `XINFO CONSUMERS`'ta eski (ölmüş) worker adları da görünüyor: ölü
  consumer'lar gruptan silinmiyor (bilinen sınır).
- Mesajın içi sadece `run_id`. Redis "kapı zili", durum taşımıyor.

---

## Lab 4: Aynı mesaj tekrar gelirse (I8)

Bitmiş bir run'ı elle tekrar duyur:

```powershell
Invoke-Redis XADD replay:runs '*' run_id $id
uv run replay events $id
```

**Gözle:** Event sayısı hâlâ 13. Worker'lar bir şey yazmadı. Ama:

```powershell
Invoke-Sql "SELECT fencing_token FROM leases WHERE run_id = '$id'"
```

Token Lab 2'deki 1'den 3'e çıktı (Lab 3'teki tekrar mesaj + bu). Worker,
run'ın bittiğini ancak lease **aldıktan sonra** öğreniyor. Her bakış yeni bir
token demek.

Şimdi bozuk bir mesaj gönder:

```powershell
Invoke-Redis XADD replay:runs '*' run_id bu-bir-uuid-degil
```

**Gözle:** Bir worker `Dropping unreadable message ...` yazar ve mesajı
onaylar.

**Anlaman gereken:** Teslim **at-least-once**, etki **tek**. Tekrar gelen mesaj
`start_run`'da "zaten bitmiş" görülüp bırakılıyor (`DONE`). Bozuk mesaj sonsuz
döngüye girmesin diye atılıyor (poison message).

---

## Lab 5: Çökme noktası ve kaldığı yerden devam

**T1, T2, T3'ü durdur** (her birinde bir kez Ctrl+C). Bu lab'da süreci elle
yöneteceğiz.

```powershell
$id = uv run replay runs create "cokme" --model single_tool
$env:REPLAY_CRASH_AT = "before:ToolResulted"
uv run replay worker --once
$LASTEXITCODE                     # 137
Remove-Item Env:REPLAY_CRASH_AT
uv run replay events $id          # 6 event, sonuncusu ToolRequested
Invoke-Sql "SELECT fencing_token, expires_at, now() FROM leases WHERE run_id = '$id'"
```

**Gözle:** Process "kill -9 gibi" öldü: `finally` çalışmadı, lease
**bırakılmadı**, `expires_at` 30 sn sonrasını gösteriyor.

Hemen tekrar dene:

```powershell
uv run replay worker --once       # (eski bozuk run'lar için "Skipping" basabilir)
uv run replay events $id          # hâlâ 6
```

**Anlaman gereken:** Ölü worker'ın lease'i canlıyken kimse run'a
dokunamıyor (`find_runnable` canlı lease'li run'ları vermiyor).

30 sn bekle:

```powershell
Start-Sleep 31
uv run replay worker --once
uv run replay events $id          # 13 event, RunSucceeded
Invoke-Sql "SELECT fencing_token FROM leases WHERE run_id = '$id'"   # 2
```

**Anlaman gereken:**

- Yeni worker token 2 aldı.
- 1. adım için ikinci `LlmRequested` **yok**: LLM'e tekrar gidilmedi,
  kayıttaki cevap kullanıldı.
- Tool claim edilmişti ama sonuç yoktu (`UNKNOWN`). `echo` idempotent olduğu
  için tekrar çalıştırıldı. `uv run replay runs show $id` ile
  `attempts=2`'yi gör (Lab 13).
- seq'ler boşluksuz: hiçbir şey eksik değil, iki kez yazılmamış.

Farklı noktalarla tekrarla ve her birinde **önce tahmin et**:
`after:LlmRequested` (LLM'e tekrar gidilir mi?), `after:LlmResponded`,
`before:RunSucceeded`.

---

## Lab 6: Takeover, gerçek bir worker'ı öldürmek

T1 (publisher), T2 ve T3 (worker) tekrar çalışsın.

```powershell
$id = uv run replay runs create "yavas" --model slow
```

`slow` senaryosunda her LLM cevabı 3 sn sürer. T2 veya T3'ten hangisi
`Working on run <id>` yazdıysa onun PID'ini al ve T4'ten öldür:

```powershell
Stop-Process -Id <pid> -Force
Invoke-Sql "SELECT worker_id, fencing_token, expires_at, now() FROM leases WHERE run_id = '$id'"
Invoke-Redis XPENDING replay:runs workers
```

**Gözle:**

- `XPENDING`: 1 mesaj, ölü worker'ın üzerinde.
- Lease 30 sn içinde biter.
- Yaklaşık **60 sn** sonra yaşayan worker mesajı `XAUTOCLAIM` ile alır ve
  `Working on run` yazar.
- Bitince: `fencing_token = 2`, `worker_id` diğer worker.

```powershell
uv run replay events $id
```

**Anlaman gereken:**

- Neden 60 sn? `XAUTOCLAIM` için en az bekleme süresi 60 sn, lease 30 sn.
  Mesaj devralındığında lease çoktan bitmiş oluyor (Bölüm 11).
- Event listesinde ölümün izi var mı? Ölüm sırasında yarım kalan
  `LlmRequested` varsa yeni worker aynı isteği tekrar gönderdi; ikinci bir
  `LlmRequested` yazmadı.

---

## Lab 7: Nazik durdurma (Ctrl+C bir kez)

`--model slow` ile bir run oluştur, onu işleyen worker'da **bir kez** Ctrl+C.

**Gözle:** `Stopping after the current action`. Worker elindeki eylemi
bitirip çıkar. Run `running` kalır.

```powershell
Invoke-Redis XPENDING replay:runs workers   # 1: mesaj onaylanmadı
```

60 sn sonra diğer worker devralır ve bitirir.

**Anlaman gereken:** `Outcome.STOPPED` tek onaylanmayan sonuç. Run yarım
kaldığı için mesajın başka bir worker'a geçmesi gerekiyor. Lab 6'dan farkı:
burada lease **bırakıldı** (`finally` çalıştı). Sadece mesajın 60 sn beklemesi
gerekti.

İki kez Ctrl+C: `SystemExit(130)`, "hemen çık".

---

## Lab 8: Redis çöker (I7)

```powershell
docker stop replay-redis
1..3 | ForEach-Object { uv run replay runs create "redissiz $_" --model single_tool }
Invoke-Sql "SELECT count(*) FROM outbox WHERE published_at IS NULL"
uv run replay runs list --limit 3
```

**Gözle:** Publisher `Redis unavailable ...; retrying in Ns` yazıyor ve
bekleme süresi 1, 2, 4... diye artıyor (en fazla 30). Worker'lar da aynı
uyarıyı veriyor. Run'lar `pending`, outbox'ta 3 gönderilmemiş satır.

```powershell
docker start replay-redis
```

**Gözle:** Birkaç saniye (en fazla ~30) sonra publisher satırları gönderir,
worker'lar run'ları bitirir.

**Anlaman gereken:** Redis yokken hiçbir şey kaybolmadı, sadece gecikti.
Gerçeğin kaynağı Postgres; outbox mesajları sakladı. Bu transactional
outbox'ın tüm amacı.

---

## Lab 9: Sweeper (her şey kaybolursa)

Senaryo: Mesaj Redis'e gitti, sonra Redis onu kaybetti. Bunu taklit edeceğiz.
**T2 ve T3'ü durdur**, T1 (publisher) çalışsın.

```powershell
$id = uv run replay runs create "kayip" --model single_tool
Start-Sleep 2                                         # publisher göndersin
Invoke-Sql "SELECT published_at FROM outbox WHERE payload->>'run_id' = '$id'"
Invoke-Redis DEL replay:runs                          # Redis "kaybetti"
```

Artık run `pending`, outbox "gönderildi" diyor, Redis'te mesaj yok. Worker'ları
(T2, T3) başlat: hiçbir şey olmaz. Yaklaşık 60–75 sn bekle.

**Gözle:** Publisher logunda `Run <id> has no owner; announcing it again`,
ardından worker'lar run'ı işler.

```powershell
Invoke-Sql "SELECT id, created_at, published_at FROM outbox WHERE payload->>'run_id' = '$id'"
```

İki outbox satırı: biri orijinal, biri sweeper'ın.

**Anlaman gereken:**

- Sweeper'ın üç koşulu: bitmemiş, canlı lease yok, 60 sn'dir dokunulmamış ve
  yakın zamanda duyurulmamış.
- Neden 60 + 15 sn? Grace 60 sn, sweeper 15 sn'de bir çalışıyor.
- Worker'lar `DEL` sonrası grubu nasıl yeniden buldu? `XREADGROUP` hata
  verince (`NOGROUP`) `ensure_group` tekrar çalıştı.
- Sweeper `dead` run'ları duyurmaz; yoksa DLQ'dakiler dönüp dururdu.

---

## Lab 10: Event log'u bozmaya çalış

```powershell
Invoke-Sql "UPDATE events SET type = 'Hack' WHERE seq = 1"
Invoke-Sql "DELETE FROM events WHERE seq = 1"
```

**Gözle:** `ERROR: events table is append-only`.

**Anlaman gereken:** Koruma uygulamada değil veritabanında. Elle bağlanan biri
bile event log'u değiştiremiyor.

---

## Lab 11: HTTP API

Ayarların hepsinin varsayılanı var; `.env` istersen:

```powershell
Copy-Item .env.example .env       # .env yoksa
uv run uvicorn replay.main:app --port 8000      # ayrı bir terminalde
```

Tarayıcıda `http://localhost:8000/docs` adresini aç: FastAPI'nin otomatik
belgeleri. Oradan veya PowerShell'den:

```powershell
$body = '{"agent_def": {"model": "single_tool"}, "input": {"prompt": "API den"}}'
$r = Invoke-RestMethod -Method Post -Uri http://localhost:8000/runs -Body $body -ContentType "application/json"
$r
Invoke-RestMethod "http://localhost:8000/runs/$($r.id)/events" | Select-Object seq, type
```

Hatalı istek dene: `"prompt": ""`, `"max_steps": 0`, fazladan bir alan.

**Gözle:** Doğru istek 201 döner; publisher ve worker'lar run'ı işler. Hatalı
istekler 422 alır ve veritabanına hiçbir şey yazılmaz.

**Anlaman gereken:** API ile CLI aynı `create_run`'ı kullanıyor, yani outbox
akışı aynı. Doğrulama sistemin girişinde yapılıyor.

---

## Lab 12: Testleri bir gözlem aracı olarak kullan

Elle gösterilmesi zor iki şey testlerde var:

```powershell
uv run pytest -k i3 -v            # zombi worker (Windows'ta process dondurmak zor)
uv run pytest -k i1_fifty -v      # 50 eşzamanlı yazar
uv run pytest tests/integration/test_crash_resume.py -v   # 10 çökme noktası
```

Sonra Bölüm 13'teki mutation alıştırmasını yap: bir satırı boz, testi
çalıştır, `git checkout -- <dosya>` ile geri al.

---

## Lab 13: Ödeme, e-posta, retry ve DLQ (Hafta 5)

Adımlar ve komutlar [week5_mimari.md](../week5_mimari.md) "Kendin dene"
bölümünde. Sırayla yap ve her birinde önce sonucu tahmin et:

| Deney | Bak | Anlaman gereken |
|---|---|---|
| `payment` (`--tool fake_payment --no-approval`), `after:side-effect` çökmesi | `payments.log`, `runs show` | reconcile "oldu" dedi, ikinci kez çekilmedi |
| `email` (`--tool fake_email`), aynı çökme | `emails.log`, durum | sorulamıyor → `waiting_approval` |
| `email`, `after:ToolRequested` çökmesi | durum | claim yok → güvenle gönderildi |
| Mock LLM kapalıyken run | `events`: `RetryScheduled` aralıkları | backoff + jitter; 5'te `RunDead` |
| `dlq requeue` | `events`: `RunRequeued` | kaldığı yerden devam |

---

## Lab 14: İzin ve onay (Hafta 6)

Komutlar [week6_mimari.md](../week6_mimari.md) "Kendin dene" bölümünde.

| Deney | Bak | Anlaman gereken |
|---|---|---|
| `--tool fake_payment`, sonra `approvals approve` | `events` | soru ve cevap kalıcı; arada worker yok |
| Onaydan önce publisher ve worker'ları kapatıp aç | `approvals list` | soru yerinde (I6) |
| `approvals reject` | `ToolDenied`, `payments.log` | tool hiç başlamadı |
| `--tool` vermeden | `ToolDenied`, `decided_by` | varsayılan kapalı |
| `psql`: `SELECT * FROM approvals` | `decision`, `decided_by` | kimin neye izin verdiği izlenebilir |

---

## Lab 15: MCP ve injection (Hafta 7)

Komutlar [week7_mimari.md](../week7_mimari.md) "Kendin dene" bölümünde.

| Deney | Bak | Anlaman gereken |
|---|---|---|
| `issues` run'ı | `runs show`, `comments.log` | MCP tool'u da claim ve event alıyor |
| `--tool issues__add_comment` olmadan | `ToolDenied` | aynı izin hattı |
| `events` içinde ikinci `LlmRequested` | `psql` ile `payload` | modele giden metin `<tool_output>` içinde |
| `pytest tests/security -v` | senaryo adları | hangi saldırı hangi katmanda duruyor |

---

## Lab 16: Trace ve dashboard (Hafta 8)

Komutlar [week8_mimari.md](../week8_mimari.md) "Kendin dene" bölümünde.

| Deney | Bak | Anlaman gereken |
|---|---|---|
| 10 run oluştur | Grafana "Replay" | rate, p95, maliyet nereden geliyor |
| Çökme + ikinci worker | Tempo'da `lease.takeover` | trace kopmuyor, ölenin span'leri yok |
| Onaylı ödeme | aynı trace | `run.work` iki parça, arada insan |
| Redis'i durdur, run oluştur | "Outbox lag" | publisher ölçmeye devam ediyor, sayı büyüyor |
| Publisher'ı durdur | Prometheus → Alerts (5 dk) | veri yokluğu da alarm |

---

## Lab 17: Replay ve regresyon (Hafta 9)

Komutlar [week9_mimari.md](../week9_mimari.md) "Kendin dene" bölümünde.

| Deney | Bak | Anlaman gereken |
|---|---|---|
| `playback $id` | "Identical" | model ve tool'a hiç gidilmedi |
| Docker kapalıyken `.json` ile playback | yine geçer | I4 |
| `rerun` yeni prompt ile | `-` / `+` satırları | sapma noktası |
| `triage.yaml`'ı boz, pytest | `behaves` kırılır | regresyon yakalandı |
| Eski bir run'ı playback | red mesajı | strict mod |

---

## Lab 18: Yük testi (Hafta 10)

Komutlar [week10_mimari.md](../week10_mimari.md) "Kendin dene" bölümünde.
Geliştirme verine dokunmaz; ayrı bir Compose projesi kullanır.

| Deney | Bak | Anlaman gereken |
|---|---|---|
| 1 slot, 20 eşzamanlı run | ~2,5 run/s | worker bekliyor |
| Aynısı 8 slot | birkaç kat hızlı | I/O beklerken başka run |
| `open --rate 5`, 1 slot | p95 saniyeler | kuyruk büyüyor |
| `--profile` çıktısı | sorgu süreleri | darboğaz veritabanı değil |

---

## Lab 19: Chaos, SDK, panel (Hafta 11)

Komutlar [week11_mimari.md](../week11_mimari.md) içinde.

| Deney | Bak | Anlaman gereken |
|---|---|---|
| `chaos/run.py --only worker` | pencerede kaç çağrı | tehlikeli an denendi |
| `--keep` sonra `/panel` | bekleyen e-posta run'ı | sormak > tekrar göndermek |
| Örnek agent | #4 için soru | yazan tool insana sorar |
| Panelde iki run karşılaştır | `-` / `+` | davranış farkı |

## Lab 20: Konteyner yığını (Hafta 12)

Komutlar [week12_mimari.md](../week12_mimari.md) içinde.

| Deney | Bak | Anlaman gereken |
|---|---|---|
| `docker-compose.prod.yml` ile `up` (`POSTGRES_PASSWORD` boş) | hata mesajı | varsayılan parola yok |
| `exec worker id -u`, `touch /app/x` | 10001, "Read-only file system" | root değil, salt okunur |
| `docker compose ... stop postgres`, 15 sn bekle, `start postgres`, 15 sn sonra bir run aç | `ps`, `docker inspect -f '{{.RestartCount}}'`, `runs show` | Docker worker ve publisher'ı yeniden başlatır; run yaklaşık **1 dk** sonra biter (ölen worker'ın mesajı 60 sn sonra devralınır) |
| `bash deploy/smoke.sh` | son satır | README'nin söylediği çalışıyor |
| README'de bir test adını boz, `pytest tests/test_readme_claims.py` | hata listesi | iddia kanıta bağlı |

## Lab 21: Gerçek model (Hafta 13)

| Deney | Bak | Anlaman gereken |
|---|---|---|
| `LLM_PROVIDER=gemini` ve anahtar boşken `replay llm check x` | hata satırı | anahtar yoksa istek atılmaz değil, sağlayıcı reddeder; mesaj görünür |
| Yanlış anahtar ile aynı komut | `LLMAuthError` | Gemini 400 döner, biz Auth'a çeviriz |
| Var olmayan model adı | `LLMNotFoundError` | 404 yeniden denenmez |
| `LLM_PROVIDER=cokcuk` ile worker başlat | hemen çıkış, mesaj | yazım hatası ilk run'da değil başlangıçta yakalanır |
| `OTEL_EXPORTER_OTLP_ENDPOINT` açık, collector kapalı, worker başlat | tek uyarı, hızlı çıkış | bağlantı önce yoklanır |
| Başarısız run'da `replay runs show <id>` | `why:` satırı | hata nedeni olay günlüğünden okunur |
| Ollama çalışırken `LLM_PROVIDER=openai OPENAI_BASE_URL=http://localhost:11434/v1` ile `llm check <model>` | cevap | OpenAI-uyumlu adaptörün **gerçek** denemesi (yerel Ollama ile denendi: `qwen2.5:0.5b` araç çağırdı, `llama3:8b` araç desteklemediği için 400 verdi) |
| `REPLAY_API_TOKEN=abc` ile API aç, `curl /runs`, sonra `-H "Authorization: Bearer abc"` | 401, sonra 200 | token olmadan hiçbir şey okunmaz; `/healthz` açık |
| `bash deploy/smoke.sh` | son satır | token kontrolü de duman testinde |

---

## Lab sonunda kendini kontrol et

Bunları **kendi cümlelerinle** söyleyebiliyor musun?

1. Lab 2'de outbox satırı neden `published_at` boş kaldı ve Lab 3'te ne oldu?
2. Lab 5'te neden 31 sn beklemek zorunda kaldık?
3. Lab 6'da devralma neden yaklaşık 60 sn sürdü? 30 değil?
4. Lab 7'de mesaj neden onaylanmadı?
5. Lab 8'de Redis yokken run'lar neden kaybolmadı?
6. Lab 9'da sweeper olmasaydı run'ın sonu ne olurdu?
7. Bozuk run'lar neden artık tekrar tekrar duyurulmuyor?

<details><summary>Cevaplar</summary>

1. `--once` Postgres'ten doğrudan okuyor, publisher'ı kullanmıyor. Lab 3'te
   publisher satırı gönderdi; run zaten bitmiş olduğu için worker hiçbir şey
   yapmadan onayladı (`DONE`). Tekrar zararsız.
2. Ölen worker lease'ini bırakamadı (`os._exit`, `finally` yok). Lease 30 sn
   sürüyor; süre dolana kadar kimse run'ı alamaz.
3. Lease 30 sn'de bitse de mesajın devralınması için `XAUTOCLAIM`'in 60 sn'lik
   en az bekleme süresi geçmeli. Bu bilerek TTL'den uzun tutuldu.
4. Run yarım kaldı (`STOPPED`). Onaylanırsa mesaj PEL'den çıkar ve run ancak
   sweeper'la kurtulurdu. Onaylanmayınca başka worker 60 sn sonra devralır.
5. Mesajlar outbox'ta, Postgres'te bekledi. Publisher Redis gelince gönderdi.
6. Sonsuza kadar `pending` kalırdı: outbox "gönderildi" diyor, Redis'te mesaj
   yok, kimse bakmıyor.
7. `dead` durumundalar; sweeper ve `find_runnable` yalnız `pending` ve
   `running` run'lara bakıyor.

</details>
