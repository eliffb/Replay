# Hafta 4 notları: mimari ve kod

## Büyük resim

```
replay runs create / POST /runs
   └─▶ Postgres, tek transaction: runs + events(RunCreated) + outbox
                                                      │
replay publisher  ◀── outbox (SKIP LOCKED) ───────────┘
   ├─▶ XADD replay:runs {run_id}  → published_at yaz
   └─ sweeper: sahipsiz bitmemiş run'ları outbox'a yeniden yazar
                                                      │
replay worker (istediğin kadar) ◀── XREADGROUP / XAUTOCLAIM
   ├─ lease al (Postgres)      ── alamazsan: başkası çalışıyor, XACK
   ├─ heartbeat (TTL/3'te bir)
   ├─ drive: her yazma fencing token kontrolüyle
   └─ lease bırak, XACK
```

Kural: **Redis yalnızca kapı zili**. Mesaj "şu run'a bak" der, durum taşımaz.
Kimin yazacağına Postgres'teki lease karar verir.

## Dosyalar

| Dosya | Ne yapar? |
|---|---|
| `migrations/0004_outbox_and_leases.sql` **yeni** | `outbox` ve `leases` tabloları |
| `store/outbox.py` **yeni** | `enqueue_run`, `publish_batch` (gönder, sonra işaretle), `sweep_orphans` |
| `store/leases.py` **yeni** | `acquire`, `renew`, `release`, `check`; `LeaseLostError` |
| `queue/streams.py` **yeni** | Redis Streams işlemleri: grup kurma, okuma, devralma, onay |
| `queue/publisher.py` **yeni** | `Publisher` süreci ve `replay publisher` komutu |
| `store/runs.py` | `create_run` outbox'a yazar; `record_event` fencing token kontrol eder; `claim_run` yerine `find_runnable` + `start_run` |
| `worker/runner.py` | Advisory lock kalktı. `work_on`: lease → heartbeat → drive → bırak. `serve`: Redis tüketicisi. `drain`: Redis'siz |
| `worker/main.py` | İki bağlantı (iş + lease), `REDIS_URL`, `REPLAY_LEASE_SECONDS` |
| `cli/main.py` | `replay publisher` komutu |
| `settings.py` | `redis_url()` |
| `compose.yaml` | Redis append-only modda |

Okuma sırası: `leases.py` → `outbox.py` → `runner.py` (`work_on`, sonra
`serve`) → `streams.py` → `publisher.py`.

## Bir yazmanın yolu

```
record_event(..., fencing_token=7)
  BEGIN
    SELECT 1 FROM leases WHERE run_id=… AND fencing_token=7
                           AND expires_at > now FOR SHARE   ← yoksa LeaseLostError
    events'e ekle, runs/steps/snapshot güncelle
  COMMIT
```

`FOR SHARE`, lease satırını transaction bitene kadar sabitler. Devralmak
isteyen worker bu yazmanın bitmesini bekler; ikisi üst üste binemez.

## Mesaj ne zaman onaylanır (XACK)?

| `work_on` sonucu | Anlamı | XACK? |
|---|---|---|
| `WORKED` | Run bitti | Evet |
| `DONE` | Zaten bitmişti (tekrar mesaj) | Evet |
| `BUSY` | Başka worker'da | Evet: o bitirir, ölürse sweeper var |
| `LOST` | Lease'imiz gitti, başkası devraldı | Evet |
| `BROKEN` / `MISSING` | Okunamayan geçmiş / böyle run yok | Evet |
| `STOPPED` | Ctrl+C ile durduk, run yarım | **Hayır**: başka worker 60 sn sonra devralır |

Worker çökerse XACK hiç gelmez, mesaj PEL'de kalır ve `XAUTOCLAIM` ile
başkasına geçer.

## Kararlar

| Karar | Neden |
|---|---|
| Lease Postgres'te, Redis'te değil | Event'lerle aynı transaction'da kontrol edilebilsin |
| Her alışta token +1 | Eski sahibi yeni sahipten ayırmanın tek güvenilir yolu |
| Heartbeat ayrı bağlantıda | Run'ın transaction'ının içine düşmesin |
| Lease bitince satır silinmez | Token sayacı kaybolmasın, hep artsın |
| Sweeper da outbox'a yazar | Redis'e giden tek yol publisher olsun |
| `--once` Redis'siz çalışır | Script ve testler için basit yol |

ADR'ler: [004](../adr/004-run-queue-and-leases.md),
[005](../adr/005-transactional-outbox.md).

## Kendin dene

```powershell
docker compose --profile core --profile queue --profile ai up -d --build
uv run replay db migrate

# 1. terminal
uv run replay publisher
# 2. ve 3. terminal: iki worker
uv run replay worker
uv run replay worker

# 4. terminal
1..5 | ForEach-Object { uv run replay runs create "deneme $_" --model single_tool }
uv run replay runs list
```

Worker loglarında run'ların iki worker'a dağıldığını gör.

**I7'yi elle dene:** `docker stop replay-redis`, birkaç run oluştur (publisher
uyarı basar, run'lar `pending` kalır), `docker start replay-redis`: birkaç
saniye içinde hepsi işlenir.

**Takeover'ı dene:** `--model slow` ile run oluştur. Onu işleyen worker'ın
PID'ini logdaki `Worker <makine>-<pid> started` satırından al ve
`Stop-Process -Id <pid> -Force` ile öldür. Mesaj 60 sn onaysız kalınca
(`XAUTOCLAIM`) diğer worker alır; lease o sırada (30 sn) çoktan bitmiştir.

## Bilinen sınırlar

(Hafta 4 sonundaki durum. Tool, retry ve DLQ sınırları Hafta 5'te ele alındı:
[week5_mimari.md](week5_mimari.md).)

- Zombi worker yazamaz ama lease'i bittikten sonraki ilk yazmasına kadar bir
  **tool çalıştırabilir**. Hafta 5: `tool_executions` + lease token.
- Takeover'da hâlâ ADR-002 kuralı: idempotent olmayan yarım tool → run
  `ToolOutcomeUnknown` ile düşer (Hafta 5: `UNKNOWN` durumu, reconcile).
- Retry/backoff yok; sürekli çöken bir run sürekli yeniden denenir (Hafta 5: DLQ).
- `outbox` hiç temizlenmiyor (Hafta 10 öncesi).
- Publisher outbox'ı 0,2 sn'de bir yokluyor; `LISTEN/NOTIFY` ile kaldırılabilir.
- Lease süresi worker saatiyle hesaplanıyor; saatlerin NTP ile yakın olduğunu
  varsayıyoruz.
- I7 testi "Redis kapalı"yı dinlenmeyen bir portla simüle ediyor; gerçek
  container durdurma elle denenebilir (yukarıda).
