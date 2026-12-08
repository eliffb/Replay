# Rehber 08: Kalıcı run deposu

> Hafta 5 notu: `record_event` yeni event'lerin tablolarını da yazıyor
> (`tool_executions`, `dead_letters`, gecikmeli outbox), `start_run` stall
> sayıyor, `requeue` ve `bury_broken_run` eklendi: [Bölüm 16](16_idempotency_retry_dlq.md).
> Hafta 6: `record_event` `approvals` tablosunu da yazıyor; `decide_approval` ve
> `expire_approvals` eklendi: [Bölüm 17](17_izin_onay.md).

`store/runs.py`. Event'lerin ve türetilmiş tabloların birlikte yazıldığı yer.

## 1. Hibrit model (ADR-003)

| Veri | Rolü | Değişir mi? |
|---|---|---|
| `events` | Gerçeğin kaynağı | Yalnız ekleme |
| `runs.status`, `steps` | Hızlı sorgu için türetilmiş | Güncellenir |
| `snapshots` | Fold'u hızlandıran önbellek | Ekleme |

Kural: Türetilmiş veri event ile **aynı transaction'da** yazılır, bu yüzden
ikisi asla çelişmez. `runs list` komutu tüm geçmişleri fold etmek yerine
`runs.status`'u okur.

## 2. Fonksiyonlar

### `create_run`

```python
with conn.transaction():
    INSERT INTO runs (... status='pending', last_seq=0 ...)
    append_event(RunCreated(input))       # seq 1
    enqueue_run(conn, run_id, now)        # outbox satırı (Bölüm 11)
```

Üç yazma, tek transaction. Ya run tamamen vardır ve duyurulmuştur, ya hiç yoktur.

### `load_events` ve `load_state`

```python
def load_state(conn, run_id) -> RunState:
    en son snapshot (state_version == STATE_VERSION)
    okunamazsa: yok say (sadece önbellek)
    events = load_events(after_seq=snapshot.upto_seq)
    return fold(events, initial=snapshot)
```

Okunamayan event (pydantic `ValidationError`) → `InvalidEventError`. Bozuk
geçmiş ayrı bir hata tipiyle işaretlenir; worker onu atlar (Bölüm 10).

### `record_event`: her yazmanın geçtiği kapı

```python
with conn.transaction():
    if fencing_token is not None:
        leases.check(conn, run_id, fencing_token, now)     # I3 (Bölüm 09)
    seq = append_event(conn, run_id, event, now)
    UPDATE runs SET status = state.status, retry_at = state.retry_at
    StepStarted   → INSERT INTO steps (..., 'running', attempts=1)
    StepCompleted → UPDATE steps SET status = 'completed'
    RunFailed / RunDead → açık adımı 'failed' yap (RunDead: dead_letters'a ekle)
    ToolResulted  → tool_executions: SUCCEEDED / FAILED
    RetryScheduled → steps.attempts+1, outbox(available_at)
    RunRequeued   → dead_letters kapat, outbox
    ApprovalRequested → approvals satırı
    ApprovalDecided   → approvals kapat, outbox (+ belirsiz onayında claim PENDING)
    seq % snapshot_every == 0 → INSERT INTO snapshots (state)
return seq
```

Dikkat: `state` parametresi **event uygulandıktan sonraki** durum. Çağıran
(`emit`) önce `apply` yaptığı için elinde zaten var; `record_event` bir daha
fold etmez.

Snapshot her 10 event'te bir (`SNAPSHOT_EVERY = 10`, testlerde 4). 13
event'lik bir run'ın 1 snapshot'ı olur (seq 10).

### `find_runnable`

```sql
SELECT r.id FROM runs r
WHERE r.status IN ('running', 'pending')
  AND (r.retry_at IS NULL OR r.retry_at <= now)   -- retry zamanı gelmiş
  AND NOT EXISTS (canlı lease)
ORDER BY (r.status = 'running') DESC, r.created_at, r.id
LIMIT 10
```

"Sahipsiz bitmemiş run'lar, yarım kalanlar önce." Yalnız bir **ipucu**. İki
worker aynı listeyi görebilir; asıl kararı lease verir. `--once` modu ve
testler bunu kullanır.

### `start_run`

```python
state = load_state(conn, run_id)
bitmişse ya da retry zamanı gelmemişse: dokunma
stall sayacını güncelle
if state.status is PENDING:
    RunStarted yaz (fencing token ile)
stalls >= 5 → RunDead("NoProgress")
InvalidEventError → BrokenRunError
```

Hafta 3'teki `claim_run` (SKIP LOCKED + advisory lock) Hafta 4'te iki parçaya
bölündü: **bul** (`find_runnable`) ve lease aldıktan sonra **başlat**
(`start_run`). Sahiplik artık lease'te.

## 3. Hafta 3 → Hafta 4 değişimi

| Hafta 3 | Hafta 4 |
|---|---|
| Tek worker, Postgres advisory lock ile zorunlu | İstediğin kadar worker |
| `claim_run`: `FOR UPDATE SKIP LOCKED` | `find_runnable` + lease + `start_run` |
| Worker Postgres'i saniyede bir yokluyor | Redis mesajı geliyor |
| Eski worker'ın yazısını engelleyen yok | Her yazma fencing token kontrolünden geçer |

**Hafta 8:** `create_run` trace'in kökünü `runs.traceparent`'a yazar;
`trace_context` boşsa doldurur; `record_event` commit'ten sonra metrikleri
sayar ([Bölüm 19](19_gozlemlenebilirlik.md)).

## Kendin yaz

1. `record_event`'i ezberden yaz. Kontrol listesi: transaction, token
   kontrolü ilk sırada, `runs.status`, üç `steps` durumu, snapshot koşulu.
2. `load_state`'i yaz. Bozuk snapshot'ta ne olmalı?
3. Bir run oluştur, çalıştır, sonra psql'de:
   ```sql
   SELECT seq, type FROM events WHERE run_id = '...' ORDER BY seq;
   SELECT * FROM steps WHERE run_id = '...';
   SELECT upto_seq, state_version FROM snapshots WHERE run_id = '...';
   ```
   `steps` tablosunu event'lere bakarak elle tahmin et, sonra karşılaştır.

## Sorular

1. Snapshot yazma ayrı bir transaction'da olsaydı ne olurdu? Zararlı mı?
2. Token kontrolü neden `append_event`'ten **önce** ve aynı transaction'da?
3. `find_runnable` iki worker'a aynı run'ı verirse ne olur?
4. `runs.status` ile fold edilen durum çelişirse hangisine inanırsın?

<details><summary>Cevaplar</summary>

1. Event yazılıp snapshot yazılamadan çökme olursa sadece snapshot eksik
   kalırdı. Bu zararsız, çünkü snapshot önbellek: bir sonraki okuma biraz daha
   fazla event fold eder. Yine de aynı transaction'da yazmak daha basit ve
   tutarlı.
2. Ayrı transaction'da olsaydı kontrol ile yazma arasında lease başkasına
   geçebilirdi (kontrol-sonra-yap yarışı, TOCTOU). Aynı transaction'da ve
   `FOR SHARE` ile kontrol yazma bitene kadar geçerli kalır.
3. İkisi de `acquire` dener. Biri lease alır, diğeri `None` alır ve `BUSY`
   döner. Run bir kez işlenir.
4. Event'lere. Türetilmiş veri event'lerden yeniden hesaplanabilir. Ama
   çelişki zaten olmamalı (aynı transaction); olursa bu bir hata.

</details>
