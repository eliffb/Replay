# Rehber 10: Worker

`worker/runner.py` (`Worker` sınıfı), `worker/main.py` (process),
`faults.py` (çökme noktaları). Önceki bölümlerdeki parçaları birleştiren yer.

## 1. Katmanlar

```
main.py      process: sinyaller, bağlantılar, LLM istemcisi seçimi
  └─ Worker.serve / drain        mesaj nereden gelecek? (Redis / Postgres)
       └─ Worker.work_on(run_id) tek run: lease → heartbeat → çalıştır → bırak
            └─ _run_leased       start_run, hata yönetimi
                 └─ _execute     AgentConfig'i oku, drive(PostgresSink)
```

## 2. `Outcome`: bir run'a bakmanın 8 sonucu

| Outcome | Anlamı | Redis mesajı onaylanır mı? |
|---|---|---|
| `WORKED` | Run sonuna ulaştı (başarı veya başarısızlık) | Evet |
| `STOPPED` | Ctrl+C; run yarım | **Hayır**, başkası devralsın |
| `DONE` | Zaten bitmişti (tekrar mesaj) | Evet |
| `BUSY` | Başkasında lease var | Evet |
| `LOST` | Çalışırken lease'i kaybettik | Evet |
| `WAITING` | Retry zamanını ya da insanı bekliyor | Evet |
| `BROKEN` | Geçmiş okunamıyor, DLQ'ya taşındı | Evet |
| `MISSING` | Böyle bir run yok | Evet |

Sonucu bir enum yapmak, "mesajla ne yapayım?" kararını tek bir yere (`_handle`)
toplamayı sağlıyor.

## 3. `work_on`: bir run'ın kiralanması

```python
lease = acquire(...)          # RunNotFoundError → MISSING; None → BUSY
lost = asyncio.Event()
heartbeat = create_task(self._heartbeat(lease, lost))
try:
    return await self._run_leased(lease, lambda: should_stop() or lost.is_set())
except LeaseLostError:
    return LOST
finally:
    heartbeat.cancel(); await heartbeat (CancelledError yutulur)
    release(...)              # başarısızsa: logla, lease zaten süreyle biter
```

**`should_stop` birleşimi:** Heartbeat lease'i kaybettiğini fark ederse
`lost` olayı set edilir; döngü bir sonraki turda durur. Yani lease kaybı iki
yoldan yakalanır: heartbeat'ten (erken, nazik) ve `check`'ten (kesin).

**`finally` içinde release:** Hangi yoldan çıkılırsa çıkılsın lease bırakılır.
Process `kill -9` ile ölürse `finally` çalışmaz; o zaman lease 30 sn sonra
kendiliğinden biter. Lease'in güzelliği bu: temizlik garanti değil, gerek de yok.

**Hafta 8:** lease alındıktan sonra iş `run.work` span'inin içinde yapılır;
birinden devralınmışsa `lease.takeover` yazılır
([Bölüm 19](19_gozlemlenebilirlik.md)).

## 4. Heartbeat ve event loop

```python
async def _heartbeat(self, lease, lost):
    while True:
        await asyncio.sleep(self._heartbeat_seconds)     # TTL/3 = 10 sn
        try:
            alive = await asyncio.to_thread(renew, ...)
        except psycopg.Error:
            continue                                     # tekrar dene
        if not alive:
            lost.set(); return
```

**Kritik nokta:** Heartbeat, `drive` ile **aynı event loop**'ta çalışan bir
task. `drive` event loop'u bloklayan bir şey yaparsa (senkron veritabanı
çağrısı, `time.sleep`, büyük dosya okuma) heartbeat zamanında çalışamaz ve
lease boşuna biter. Bu yüzden:

- Tüm psycopg çağrıları `asyncio.to_thread` ile (psycopg'nin senkron sürümü
  kullanılıyor)
- Dosya yazan tool da `to_thread` ile
- LLM çağrısı `httpx.AsyncClient` ile, zaten async

**İki bağlantı neden?** `conn` run'ın yazmaları için, `lease_conn` heartbeat
için. Heartbeat'in UPDATE'i run'ın transaction'ının içine düşmesin, ve iki
thread aynı bağlantıyı aynı anda kullanmasın. Bir psycopg bağlantısı aynı
anda tek komut çalıştırır.

## 5. `_run_leased`: hata yönetimi tablosu

| Hata | Ne yapılır? | Neden? |
|---|---|---|
| `BrokenRunError` (start_run'da) | `_bury`: DLQ'ya taşı, `BROKEN` | Bozuk tek kayıt kuyruğu tıkamasın, sürekli denenmesin |
| `LeaseLostError` | Yukarı fırlat → `LOST` | Başkası sahip, sessizce çekil |
| `InvalidEventError` | `_bury`: DLQ, `BROKEN` | Geçmiş okunamıyorsa güvenle eklenecek bir şey yok |
| `psycopg.DataError` | `RunFailed("UnstorableEvent")` | Postgres bu veriyi reddetti (ör. çok büyük sayı) |
| Diğer `psycopg.Error` | Fırlat, worker durur | Veritabanı sorunu: yarım bilgiyle devam etme; yeniden başlayınca run devam eder |
| Diğer `Exception` | `RunFailed("InternalError")` | Motorda bir bug; run'ı düşür, worker yaşasın |

`_fail`: Durumu yeniden yükler, hâlâ `running` ise `RunFailed` yazar
(fencing token'la).

`worker/main.py` açılışta, `REPLAY_MCP_CONFIG` verilmişse MCP tool'larını
keşfeder (Hafta 7).

`_execute`: `agent_def`'i `AgentConfig` olarak doğrular (bozuksa
`InvalidRunDefinition`), prompt yoksa yine düşürür, sonra `PostgresSink` ile
`drive`.

## 6. `PostgresSink` ve çökme noktaları

```python
async def append(self, event, state):
    crash_point(f"before:{event.event_type}")
    await asyncio.to_thread(record_event, ..., self._lease.token)
    crash_point(f"after:{event.event_type}")
```

`faults.py`:

```python
def crash_point(name):
    if os.environ.get("REPLAY_CRASH_AT") == name:
        os._exit(137)
```

`os._exit` (alt çizgili) `sys.exit` değil: `finally` blokları, `atexit`,
commit hiçbiri çalışmaz. Tam `kill -9` gibi. 137 = 128 + 9 (SIGKILL'in
geleneksel çıkış kodu). Çökme testleri bu adlarla worker'ı tam istenen yerde
öldürür: `before:ToolResulted` = tool çalıştı ama sonucu yazılmadı.
`slow_point` (Hafta 11) aynı yerde öldürmeden bekletir; chaos testi kullanır.

## 7. İki çalışma modu

**`drain` (`--once`):** Postgres'te `find_runnable` ile run bul, `work_on`;
iş kalmayınca çık. Redis gerekmez. Script ve testler için.

**`serve`:** Redis Streams tüketicisi (Bölüm 11):

```python
while not should_stop():
    ensure_group (gerekirse)
    messages = claim_stale(60 sn) or read_new(block 1 sn)
    RedisError → bekle (1, 2, 4 ... 30 sn), grubu yeniden kur
    her mesaj için _handle
```

Önce **sahibi ölmüş** mesajlara bakılır, sonra yenilere. `_handle`:
`work_on`, sonra `STOPPED` değilse `XACK`.

## 8. Process: `worker/main.py`

- **Sinyaller:** İlk Ctrl+C/SIGTERM bir `threading.Event` set eder ("elindeki
  eylemi bitir"). İkincisi `SystemExit(130)` ("hemen çık").
  `threading.Event` çünkü sinyal handler'ı ana thread'de çalışır, değer her
  yerden okunabilir.
- **worker_id:** `f"{hostname}-{pid}"`. Lease'te ve Redis consumer adında
  görünür. Birden çok slot varsa sonuna `-0`, `-1`... eklenir.
- **Slotlar (Hafta 10):** `--concurrency` / `REPLAY_CONCURRENCY` (varsayılan
  8) kadar `Worker`, `serve_all` ile yan yana çalışır; `--once` tek slottur
  ([Bölüm 21](21_performans.md)).
- **LLM seçimi:** `LLM_PROVIDER=gemini` → `GeminiClient`, değilse
  `MockClient(LLM_BASE_URL)`.
- **Bağlantılar:** Slot başına iki tane, hepsi `autocommit=True`.
- `REPLAY_LEASE_SECONDS` (varsayılan 30), `REPLAY_CLAIM_IDLE_SECONDS`
  (varsayılan 60, Hafta 11).

## Kendin yaz

1. `work_on`'u ezberden yaz: acquire, heartbeat task, try/except/finally.
2. `_handle`'ı yaz ve her `Outcome` için XACK kararını gerekçelendir.
3. Deney: `REPLAY_CRASH_AT=before:ToolResulted uv run replay worker --once`
   çalıştır, `replay events <id>` ile son event'e bak. 31 sn bekle,
   tekrar `--once`. Event sayısı 13 mü? (`week3_mimari.md` "Kendin dene".)
4. Deney: `$env:REPLAY_LEASE_SECONDS = "2"` ile iki worker başlat ve
   `--model slow` ile run oluştur (LLM cevabı 3 sn sürüyor). Heartbeat 0,67
   sn'de bir çalışıyor; lease kaybolmamalı. Neden? Sonra bir testte
   `make_worker(lease_ttl=timedelta(seconds=2), heartbeat_seconds=60)` ile
   heartbeat'i TTL'den seyrek yap: ne olur? (Kodda heartbeat ortam değişkeniyle
   ayarlanamıyor, yalnız `Worker` parametresi.)

## Sorular

1. `drive` içinde senkron `record_event` doğrudan çağrılsaydı ne bozulurdu?
2. `STOPPED`'da neden XACK yok?
3. `psycopg.OperationalError` (bağlantı koptu) olunca neden run'ı
   `RunFailed` yapmıyoruz?
4. `os._exit` yerine `sys.exit` kullansaydık çökme testleri neyi test etmiş
   olurdu?
5. Bozuk run neden bellekte bir kümeye değil DLQ'ya yazılıyor?

<details><summary>Cevaplar</summary>

1. Event loop bloklanırdı: heartbeat zamanında çalışamaz, lease biter, başka
   worker devralır. Kendi worker'ımız da `LeaseLostError` alırdı. Ayrıca
   Ctrl+C ve diğer task'lar da beklerdi.
2. Run yarım kaldı. Mesaj onaylanmazsa PEL'de kalır ve 60 sn sonra başka bir
   worker `XAUTOCLAIM` ile alır. Onaylasaydık yalnız sweeper kurtarabilirdi
   (daha geç).
3. Hata run'dan değil altyapıdan. Run'ı düşürmek, sağlam bir run'ı kalıcı
   olarak öldürmek olurdu. Worker durur; run `running` kalır ve lease bitince
   başka biri devam eder.
4. `finally` blokları çalışırdı: lease bırakılır, transaction'lar düzgün
   kapanırdı. Gerçek bir çökmeyi değil, nazik bir kapanışı test etmiş olurduk.
5. Bellekteki küme (Hafta 4'teki `_broken`) yeniden başlayınca unutulur ve
   sweeper run'ı sürekli yeniden duyururdu. `dead` durumu kalıcıdır; tüm
   worker'lar ve sweeper onu atlar.

</details>
