# Hafta 5 notları: mimari ve kod

## Büyük resim: bir tool çağrısı artık nasıl?

```
ToolRequested event'i            "model bunu istedi"
claim (tool_executions=RUNNING)  "çalıştırmak üzereyim"   ← fencing token kontrolü
tool'u çalıştır                  (yan etki burada)
ToolResulted + SUCCEEDED/FAILED  tek transaction
```

Çökme noktasına göre devam eden worker ne görür:

| Öldüğü yer | Gördüğü | Karar |
|---|---|---|
| `ToolRequested` sonrası | Satır yok | Kesinlikle çalışmadı → çalıştır |
| Claim sonrası | `RUNNING` | `UNKNOWN` politikası |
| Yan etki sonrası | `RUNNING` | `UNKNOWN` politikası (ikisi ayırt edilemez) |
| `ToolResulted` sonrası | Sonuç kayıtlı | Devam |

## Retry'ın yolu

```
LLM 500 verdi
  └─ tek transaction: RetryScheduled(retry_at) + runs.retry_at
                      + outbox(available_at = retry_at)
  └─ worker lease'i bırakır, XACK, başka işe geçer
publisher: zamanı gelince mesajı gönderir
worker: alır, kayıttaki aynı isteği tekrar yollar
```

## Dosyalar

| Dosya | Ne yapar? |
|---|---|
| `migrations/0005_...sql` **yeni** | `tool_executions`, `dead_letters`, `runs.retry_at/claimed_seq/stalls`, `outbox.available_at` |
| `store/tool_executions.py` **yeni** | `claim`, `mark_unknown`, `finish`, `fail_attempt` |
| `store/dead_letters.py` **yeni** | DLQ kayıtları |
| `retry.py` **yeni** | Backoff + full jitter, `RetryPolicy` |
| `tools/claims.py` **yeni** | `ToolIntent`, `Claim` |
| `llm/ratelimit.py` **yeni** | Redis token bucket (Lua) |
| `events.py` | `RetryScheduled`, `ApprovalRequested`, `RunDead`, `RunRequeued` |
| `core/fold.py` | Yeni event'ler, `attempts`, `retry_at`; `STATE_VERSION = 2` |
| `tools/registry.py` | `ToolContext`, `RetryableToolError`, `idempotency_key` |
| `tools/builtin.py` | `fake_payment` (reconcile'lı), `fake_email` (reconcile'sız) |
| `worker/agent_loop.py` | Claim, UNKNOWN politikası, retry |
| `worker/runner.py` | `Outcome.WAITING`; bozuk run DLQ'ya |
| `store/runs.py` | Yeni event'lerin tabloları; `requeue`; stall sayacı |
| `cli/main.py` | `replay dlq list / requeue`; `runs show` tool durumları |

Okuma sırası: `agent_loop.py` (`call_tool`, `retry_later`) →
`tool_executions.py` → `runs.py` (`record_event`, `start_run`) →
`outbox.py` → `ratelimit.py`.

## Kararlar

| Karar | Neden |
|---|---|
| Retry event olarak kaydedilir | Worker ölse de bekleme kaybolmaz; bekleme sırasında worker boşta kalmaz |
| `retry_at` event'in içinde | Rastgele jitter replay'de tekrar hesaplanmasın |
| Claim'de fencing kontrolü | Zombi worker tool'u başlatamaz bile |
| Timeout (idempotent değil) = UNKNOWN | "Cevap gelmedi" "olmadı" demek değil |
| Stall sayacı | Her seferinde worker'ı öldüren run sonsuza kadar denenmesin |
| Bozuk geçmiş DLQ'ya | Her dakika yeniden duyurulmasın |
| Rate limiter fail open | Verimlilik aracı; Redis yok diye iş durmasın |

## Kendin dene

```powershell
docker compose --profile core --profile queue --profile ai up -d --build   # yeni senaryolar için --build
uv run replay db migrate
```

Migration'dan sonra ilk worker eski bozuk run'larını DLQ'ya taşır:
`uv run replay dlq list`.

**Ödemede çökme (reconcile var):**

```powershell
# Hafta 6'dan beri riskli tool izin ister:
$id = uv run replay runs create "odeme" --model payment --tool fake_payment --no-approval
$env:REPLAY_CRASH_AT = "after:side-effect"
uv run replay worker --once
Remove-Item Env:REPLAY_CRASH_AT
Start-Sleep 31
uv run replay worker --once
uv run replay runs show $id          # succeeded, fake_payment SUCCEEDED
Get-Content .sandbox\payments.log    # bu run için tek satır
```

**E-postada çökme (reconcile yok):** `--model email --tool fake_email` ile aynısı. Sonuç
`waiting_approval`, tool `UNKNOWN`.

**Retry ve DLQ:** Mock sunucuyu durdur (`docker stop replay-mock-llm`),
publisher ve worker açıkken run oluştur, `uv run replay events <id>` ile
`RetryScheduled` event'lerini izle. Sonra `docker start replay-mock-llm` ve
`uv run replay dlq requeue <id>`.

**Kill testi:** `uv run pytest -m chaos -s` (yaklaşık 3 dakika).

## Bilinen sınırlar

- `waiting_approval`'daki run'ı sürdürmek Hafta 6'da geldi
  ([week6_mimari.md](week6_mimari.md)).
- `reconcile` karşı servis henüz işlemi bitirmemişken "yok" derse tool iki kez
  çalışabilir. Gerçek serviste idempotency key'i de göndermek gerekir.
- LLM 429 beklemesi de deneme bütçesinden yer.
- Rate limiter beklerken Ctrl+C hemen etki etmez.
- `--once` zamanı gelmemiş retry'ları bekletmeden çıkar.
- `dead_letters`, `tool_executions`, `outbox` hiç temizlenmiyor.
