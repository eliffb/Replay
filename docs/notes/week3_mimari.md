# Hafta 3 notları: mimari ve kod

## Büyük resim

```
replay runs create ─┐
POST /runs ─────────┤──▶ Postgres: runs + events(RunCreated)
                    │
replay worker ──▶ claim_run (SKIP LOCKED) ──▶ load_state (snapshot + fold)
                                                     │
                                                   drive ──▶ LLM, tool'lar
                                                     │
                     record_event: event + runs + steps + snapshot (tek transaction)
```

## En önemli değişiklik

Hafta 2'de döngü ne yaptığını **yerel değişkenlerde** tutuyordu; process ölünce
kayboluyordu. Artık döngünün hafızası yok:

```
run bitmediği sürece:
    duruma bak → sıradaki tek eylemi seç → event yaz → duruma uygula
```

| Durum | Eylem |
|---|---|
| Adım açık değil, son cevap `end_turn` | `RunSucceeded` |
| Adım açık değil, sınır dolmuş | `RunFailed` |
| Adım açık değil | `StepStarted` |
| Cevap yok | (istek yoksa `LlmRequested`) LLM'i çağır, `LlmResponded` |
| Bekleyen tool var | (istek yoksa `ToolRequested`) çalıştır, `ToolResulted` |
| Bekleyen tool yok | `StepCompleted` |

Yeni başlayan run ile çökmeden dönen run **aynı koddan** geçer. Ayrı bir
"kurtarma modu" yok.

## Dosyalar

| Dosya | Ne yapar? |
|---|---|
| `core/fold.py` | `RunState`, `apply`, `fold`. İmkânsız geçmişi reddeder |
| `worker/agent_loop.py` | `drive`: durumdan eylem seçen döngü. `run_agent`: bellekte çalıştırma |
| `worker/runner.py` | `Worker`: kilit, claim, çalıştırma, hata yönetimi. `PostgresSink` |
| `worker/main.py` | Worker process'i; sinyaller, bağlantılar |
| `store/runs.py` | Run oluşturma, claim, event kaydı, snapshot |
| `store/events.py` | `append_event` (Hafta 1) |
| `cli/main.py` | `replay` komutları |
| `faults.py` | Test için adlandırılmış çökme noktaları |
| `settings.py` | Ortam değişkenleri ve `.env` |
| `events.py` | `RunStarted` ve `parse_event` eklendi |
| `routes.py` | `POST /runs` artık `agent_def` ve `input.prompt` doğruluyor |
| `migrations/0003_snapshots.sql` | Snapshot tablosu |

Okuma sırası: `fold.py` → `agent_loop.py` → `store/runs.py` → `runner.py`.

## Kararlar

| Karar | Neden |
|---|---|
| `apply` önce, kayıt sonra | İmkânsız event veritabanına hiç yazılmaz |
| Kayıt önce, bellekteki durum sonra | Yazılamayan şey olmamış sayılır |
| `RunStarted` eklendi | `runs.status` tamamen event'lerden türetilebilsin |
| Yarım LLM çağrısında kayıtlı istek aynen gönderilir | Tool listesi veya ayar değişmiş olsa da aynı istek |
| Yarım tool: idempotent değilse tekrar yok | Çift yan etki, başarısız run'dan kötü |
| Tek worker + advisory lock | `running` run'ı devralmak ancak böyle güvenli |
| Bozuk geçmişli run atlanır | Tek bozuk kayıt kuyruğu tıkamasın |
| Veritabanı hatasında worker durur | Yarım bilgiyle devam etmez; yeniden başlayınca sürer |

ADR'ler: [002](../adr/002-half-finished-step.md),
[003](../adr/003-event-sourcing-scope.md).

## Kendin dene

Önce: `docker compose --profile core up -d`

```powershell
# 1. terminal: mock LLM
uv run uvicorn mock_llm.server:app --port 8001

# 2. terminal
uv run replay db migrate
$id = uv run replay runs create "cokme denemesi" --model single_tool

$env:REPLAY_CRASH_AT = "before:ToolResulted"
uv run replay worker            # tool çalıştıktan hemen sonra ölür
uv run replay events $id        # 6 event, sonuncusu ToolRequested

Remove-Item Env:REPLAY_CRASH_AT
# Hafta 4'ten beri: ölen worker'ın lease'i 30 sn daha geçerli, önce onu bekle
Start-Sleep 31
uv run replay worker --once     # kaldığı yerden devam
uv run replay events $id        # 13 event, sonuncusu RunSucceeded
```

Dikkat: HTTP isteklerini say. Devam eden worker 1. adım için LLM'e tekrar
gitmez, kayıtlı cevabı kullanır.

Bir de `--model slow` ile bir run açıp worker'ı `Ctrl+C` ile durdur: elindeki
eylemi bitirip çıkar.

## Bilinen sınırlar

(Hafta 3 sonundaki durum. Tek worker, advisory lock ve polling sınırları
Hafta 4'te kalktı: [week4_mimari.md](week4_mimari.md).)

- Yalnız **tek** worker; ölen worker'ın işini ancak yeni başlatılan alır
  (Hafta 4: lease, heartbeat).
- Advisory lock bağlantısı koparsa ve process yaşarsa koruma zayıflar; eski
  worker'ın yazısını reddedecek **fencing token** henüz yok (Hafta 4).
- Mock sunucu kapalıysa run `failed` olur; retry yok (Hafta 5).
- `running` run'lar yenilerden önce alınır; run'ı her seferinde process'i
  öldüren bir hata sonsuz döngü yaratır (Hafta 5: deneme sayısı, DLQ).
- `steps.attempts` şimdilik hep 1.
- Outbox ve Redis yok; worker Postgres'i saniyede bir yoklar (Hafta 4).
