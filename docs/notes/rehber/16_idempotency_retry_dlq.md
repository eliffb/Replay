# Rehber 16: Idempotency, UNKNOWN, retry, DLQ, rate limit

Kapsam: Hafta 5. Önce [07](07_agent_dongusu.md) ve [09](09_lease.md)'u bil.
Kavramlar: [week5_kavramlar.md](../week5_kavramlar.md).

## 1. Problem

Hafta 4 sonunda iki açık vardı:

1. Yarım kalan, idempotent olmayan tool'da run direkt düşüyordu; "gerçekten
   oldu mu?" diye bakmıyorduk. Ayrıca `ToolRequested` yazılıp tool **hiç
   başlamadan** çökülse bile aynı muamele yapılıyordu.
2. LLM bir kez 500 verince run `failed` oluyordu. Sonsuza kadar çöken run ise
   sürekli yeniden deneniyordu.

## 2. Tablo: `tool_executions`

```
idempotency_key  PK   sha256([run_id, step_no, tool_call_id])
status                PENDING | RUNNING | SUCCEEDED | FAILED | UNKNOWN
attempt, lease_token, input, result, error_class, tool_schema_version
```

```
(yok) ──claim──▶ RUNNING ──ToolResulted──▶ SUCCEEDED / FAILED
                    │  ▲
   sahibi sustu ────┤  └── rerun / yeniden deneme
                    ▼  │
                 UNKNOWN
```

(`PENDING` planın durum listesinde var; biz satırı claim anında `RUNNING`
olarak açıyoruz.)

**Idempotency key neden böyle?** Aynı çağrının her denemesinde **aynı**
olmalı, farklı çağrılarda farklı. Üç parça da `events`'te kayıtlı, yani
devam eden worker aynı key'i hesaplar. Rastgele UUID olsaydı ve kaydetmeden
çökseydik key kaybolurdu.

## 3. `store/tool_executions.py` → `claim`

```python
with conn.transaction():
    leases.check(token)                       # zombi tool'u başlatamaz
    row = SELECT status, result ... FOR UPDATE
    satır yok            → INSERT RUNNING, attempt 1   → Claim("run")
    SUCCEEDED            → Claim("done", content)
    rerun veya FAILED    → RUNNING, attempt+1          → Claim("run")
    RUNNING / UNKNOWN    → UNKNOWN                     → Claim("unknown")
```

`ToolResulted` yazılırken `record_event` aynı transaction'da `finish` çağırır:
event ile satır asla çelişmez.

## 4. Döngüdeki karar: `agent_loop.call_tool`

```
claim
 ├─ done     → kayıtlı sonucu ToolResulted yap
 ├─ unknown  → idempotent        → claim(rerun) → çalıştır
 │             reconcile var     → sor: bulundu → sonucu yaz
 │                                      yok    → claim(rerun) → çalıştır
 │             hiçbiri           → ApprovalRequested (dur)
 └─ run      → çalıştır
```

`_run_tool` artık dört tür sonuç veriyor:

| kind | Kaynağı | İdempotent tool | İdempotent olmayan |
|---|---|---|---|
| `ok` | normal dönüş | `ToolResulted` | `ToolResulted` |
| `error` | `ToolError` | modele hata | modele hata |
| `retry` | `RetryableToolError` | retry planla | retry planla |
| `ambiguous` | timeout, beklenmeyen istisna | modele hata | `mark_unknown`, sonra reconcile için retry ya da insan |

**`ToolError` ile `RetryableToolError` sözleşmesi:** İkisini de fırlatan tool
"yan etki **olmadı**" demiş oluyor. Emin değilse başka bir istisna fırlatmalı.

## 5. Retry: uyumak yerine kaydetmek

`retry.py`:

```python
ceiling = min(cap, base * 2 ** (attempt - 1))
return rng.uniform(0, ceiling)              # full jitter
```

`retry_later` döngüde:

```
attempt = state.attempts + 1
attempt >= max_attempts → RunDead
değilse                 → RetryScheduled(retry_at)  ve drive durur
```

`record_event`, `RetryScheduled` için **aynı transaction'da**:
`runs.retry_at`, `steps.attempts + 1`, `outbox(available_at = retry_at)`.

| Kim | `retry_at` gelmeden ne yapar? |
|---|---|
| `publish_batch` | `available_at` gelmemiş satırı göndermez |
| `find_runnable` | run'ı vermez |
| `sweep_orphans` | süpürmez |
| `work_on` (erken/tekrar mesaj) | `WAITING` döner, hiçbir şey yazmaz |

**Neden `await asyncio.sleep(delay)` değil?** Worker ölürse bekleme ve sayaç
kaybolur; 60 sn bekleyen worker başka iş yapamaz; lease boşuna tutulur.

**`attempts` neden `RunState`'te?** Event'lerden fold ediliyor, yani devam eden
worker kaçıncı denemede olduğunu bilir. `LlmResponded` / `ToolResulted` /
`StepStarted` sıfırlar.

**`retry_at` neden event'in içinde?** Jitter rastgele. Sonuç kaydedilince
replay aynı geçmişi üretir (Clock/IdGen ile aynı ilke).

## 6. DLQ

Bir run `dead` olur:

| Sebep | `error_class` | Nerede? |
|---|---|---|
| Deneme bütçesi bitti | son hatanın adı | `retry_later` |
| 5 kez alındı, tek yeni event yok | `NoProgress` | `start_run` |
| Geçmiş okunamıyor | `BrokenHistory` | `bury_broken_run` |

İlk ikisi `RunDead` event'i yazar. Üçüncüsünde geçmişe güvenle bir şey
eklenemeyeceği için yalnız `runs` ve `dead_letters` değişir.

**Stall sayacı:** `runs.claimed_seq` son claim'deki `last_seq`. Yeni claim'de
`last_seq` aynıysa `stalls + 1`, ilerlemişse 0. Her seferinde process'i
öldüren bir run böyle yakalanır; normal çökme/devam sayacı artırmaz.

**Requeue:** `replay dlq requeue <id>` → `RunRequeued` (durum `dead` →
`running`), sayaçlar sıfırlanır, outbox'a mesaj. `FOR UPDATE` iki eşzamanlı
requeue'yu sıraya sokar; yoksa ikinci `RunRequeued` geçmişi bozardı.

## 7. Rate limit: `llm/ratelimit.py`

Token bucket: kova en çok `burst` jeton tutar, saniyede `rate` jeton dolar,
her LLM çağrısı bir jeton alır.

**Neden Lua?** "Oku, hesapla, yaz" üç komut olsaydı iki worker aynı jetonu
alabilirdi. Redis bir script'i **bölünmeden** çalıştırır. Saat olarak
Redis'in `TIME`'ı kullanılır: worker saatleri farklı olsa da kova tek.

**Fail open:** Redis yoksa uyarı basıp çağrıya izin verir. Rate limit
doğruluk değil verimlilik aracı; sağlayıcının 429'u zaten retry ile ele
alınıyor. (Fencing ise tersine fail closed: emin değilse yazdırmaz.)

Açmak için: `REPLAY_LLM_RATE=2`, `REPLAY_LLM_BURST=5`.

> Hafta 6: `ApprovalRequested` artık cevaplanabiliyor ve riskli tool'lar için
> önceden de soruluyor: [Bölüm 17](17_izin_onay.md).

## 8. Testler

| Test | Ne kanıtlıyor? |
|---|---|
| `test_i2_hundred_kills_no_double_side_effect` | 100 rastgele öldürmede yan etki hiç iki kez yok |
| `test_t7_payment_happens_exactly_once` | reconcile'lı tool 5 noktada da tam 1 |
| `test_t7_unknown_email_is_never_resent_blindly` | claim sonrası çökme → insan |
| `test_a_retry_waits_for_its_time` | erken hiçbir şey olmuyor |
| `test_t6_dead_after_the_budget_then_requeued` | DLQ ve requeue |
| `test_a_run_that_never_progresses_is_given_up` | stall sayacı |
| `test_a_zombie_cannot_even_start_a_tool` | claim'de fencing |
| `test_a_refused_call_stays_safe_to_repeat_after_dying` | reddedilen çağrı `FAILED`, `UNKNOWN` değil |
| `tests/unit/test_retry.py` | backoff, jitter, timeout davranışları (Docker'sız) |

İlk ölçüm (seed 1): 100 öldürme, 53 run.

| tool | sonuç | yan etki | run |
|---|---|---:|---:|
| payment | succeeded | 1 | 22 |
| email | succeeded | 1 | 14 |
| email | waiting_approval | 1 | 11 |
| email | waiting_approval | 0 | 6 |

Son iki satır dersin özeti: sistem dışarıdan bakıp "gönderildi mi?"
bilemediği için ikisine de aynı davranıyor.

## Kendin yaz

1. `claim`'i ezberden yaz; durum diyagramındaki her oku bir satırla eşle.
2. `backoff_seconds`'ı yaz. `attempt = 5000` verince ne olmalı? (`min(...,60)`
   neden var: `2.0 ** 5000` taşar.)
3. `bank_transfer` adlı bir tool tasarla: `side_effect`, `idempotent`,
   `reconcile` değerleri ne? Karşı banka idempotency key kabul ediyorsa ne
   değişir?
4. Bozma deneyi: `claim`'de `if rerun or status in (...)` yerine `if True`
   yaz. Hangi testler kırılır? (Beklenen: 2 ödeme, 2 e-posta testi ve
   `test_claim_states`.) Sonra `git checkout` ile geri al.

## Sorular

1. Claim'den sonra ama tool başlamadan çökersek e-posta gönderilmedi. Neden
   yine de insana soruyoruz?
2. `RetryableToolError`'ı yan etki **olduktan sonra** fırlatan bir tool ne
   yapar?
3. LLM yarım kalınca neden `tool_executions` benzeri bir tablo yok?
4. Retry bekleyen run için Redis mesajı kaybolursa ne olur?
5. `max_attempts=5` iken en fazla kaç çağrı yapılır?

<details><summary>Cevaplar</summary>

1. Devam eden worker "claim var, sonuç yok" görür. Tool başlamadan mı, yan
   etkiden sonra mı ölündüğünü ayırt edecek hiçbir bilgi yok. Güvenli taraf:
   belirsiz saymak.
2. Sözleşmeyi bozar: sistem "olmadı" sanıp tekrar çalıştırır, yan etki iki kez
   olur. Güvenlik tool'un dürüstlüğüne dayanıyor.
3. LLM çağrısının dış dünyada yan etkisi yok. En kötüsü iki kez ödemek; kayıtlı
   isteği tekrar göndermek yeterli.
4. Outbox satırı "gönderildi" işaretli olur, mesaj yok. `retry_at` geçip grace
   dolunca sweeper run'ı yeniden duyurur.
5. 5. Beşincisi de başarısız olunca `RetryScheduled` yerine `RunDead` yazılır.

</details>
