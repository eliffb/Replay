# Rehber 11: Kuyruk (outbox, publisher, Redis Streams, sweeper)

```
create_run ──(aynı tx)──▶ outbox ──publisher──▶ Redis stream ──worker──▶ work_on
                             ▲                                              │
                             └────────── sweeper (sahipsiz run'lar) ◀───────┘
```

Ana kural: **Redis kapı zili**. Mesaj "run X'e bak" der, başka bir şey
taşımaz. Kimin yazacağına Postgres'teki lease karar verir. Bu yüzden
kaybolan, geç kalan veya tekrarlanan mesaj zararsızdır.

## 1. Neden outbox? (ADR-005)

`create_run` hem Postgres'e hem Redis'e yazmak istiyor. İkisini kapsayan bir
transaction yok (**dual-write problemi**):

| Sıra | Arada çökersen |
|---|---|
| Postgres, sonra Redis | Run var ama duyurulmadı → unutulur |
| Redis, sonra Postgres | Worker var olmayan run'ı arar |

Çözüm: Mesajı Postgres'teki `outbox` tablosuna, run ile **aynı
transaction'da** yaz. Sonra ayrı bir süreç (publisher) bunları Redis'e taşır.

## 2. `store/outbox.py`

### `enqueue_run`

```python
INSERT INTO outbox (topic, payload, created_at, available_at)
       VALUES ('runs', {"run_id": ...}, now, NULL)   -- retry'da ileri bir zaman
```

Transaction açmaz, çağıranınkinin içinde çalışır (`create_run`, `sweep_orphans`).

### `publish_batch`: önce gönder, sonra işaretle

```python
with conn.transaction():
    rows = SELECT id, payload FROM outbox WHERE published_at IS NULL
           AND (available_at IS NULL OR available_at <= now)
           ORDER BY id LIMIT 100 FOR UPDATE SKIP LOCKED
    send(rows)                          # XADD (hata → rollback, satırlar kalır)
    crash_point("after:XADD")
    UPDATE outbox SET published_at = now WHERE id = ANY(...)
```

| Burada çökerse | Sonuç |
|---|---|
| `send`'den önce | Hiçbir şey gönderilmedi, satırlar kalır |
| `send` hata verir (Redis yok) | Rollback, satırlar kalır, sonra tekrar (I7) |
| `send`'den sonra, commit'ten önce | Mesaj gitti ama işaretlenmedi → **tekrar gönderilir** |

Yani: **en az bir kez** (at-least-once). Hiç gönderilmemesi imkânsız, iki kez
gönderilmesi mümkün. Tekrarı tüketici zararsız hale getirir (I8: lease +
event log).

**`FOR UPDATE SKIP LOCKED`:** Satırları kilitler; başka bir publisher kilitli
satırları **beklemeden atlar**. Birden çok publisher aynı satırı aynı anda
göndermez. (Brandur tek publisher + `REPEATABLE READ` + `DELETE` kullanıyor;
biz satırı silmeyip işaretliyoruz. Farklar `week4_okumalar.md`'de.)

### `sweep_orphans`: son güvence

```sql
SELECT r.id FROM runs r
WHERE r.status IN ('pending', 'running')
  AND r.updated_at < now - grace                    -- 60 sn'dir dokunulmamış
  AND (r.retry_at IS NULL OR r.retry_at <= now)     -- bilerek beklemiyor
  AND NOT EXISTS (canlı lease)                      -- kimse çalışmıyor
  AND NOT EXISTS (bu run için outbox satırı:
        gönderilmemiş VEYA son grace içinde oluşturulmuş)   -- zaten duyurulmamış
```

Bulunanlar için `enqueue_run`. Kapsadığı kayıplar: Redis mesajı kaybetti
(failover, AOF fsync penceresi), worker XACK'leyip öldü, mesaj trim edildi,
grup silindi...

Son koşul sayesinde bir run **grace başına en fazla bir kez** duyurulur;
sweeper outbox'ı şişirmez.

## 3. `queue/streams.py`: Redis Streams işlemleri

| Fonksiyon | Redis komutu | Not |
|---|---|---|
| `xadd_all` | `XADD replay:runs MAXLEN ~ 100000 * run_id <id>` | Pipeline ile tek gidiş-dönüş; `~` yaklaşık kırpma (hızlı) |
| `ensure_group` | `XGROUP CREATE replay:runs workers 0 MKSTREAM` | `BUSYGROUP` hatası = zaten var, yok say |
| `read_new` | `XREADGROUP GROUP workers <ben> COUNT 1 BLOCK 1000 STREAMS replay:runs >` | `>`: hiç kimseye verilmemiş mesajlar |
| `claim_stale` | `XAUTOCLAIM replay:runs workers <ben> 60000 0 COUNT 1` | 60 sn'dir onaylanmamış mesajları devral |
| `ack` | `XACK` | Mesajı PEL'den çıkar |

**Consumer group + PEL:** Grup içinde her mesaj tek bir tüketiciye verilir
ve onaylanana kadar o tüketicinin **Pending Entries List**'inde durur. Worker
ölürse mesaj PEL'de kalır; `XAUTOCLAIM` onu başka bir tüketiciye geçirir.

**`_parse`:** Mesajdaki `run_id` UUID değilse `run_id=None` olur. Worker
bunu "okunamaz mesaj" olarak loglar ve onaylar. Bozuk mesaj sonsuza kadar
dönmez (poison message).

`Any` tipleri: redis-py'nin tip tanımları RESP2 ve RESP3 cevap şekillerini
karıştırıyor; gerçek şekil yorumlarda yazılı.

## 4. `queue/publisher.py`: süreç

```python
serve:
    döngü:
        15 sn'de bir: sweep_once         # süresi geçen onayları da reddeder
        publish_once                     # bir batch
        RedisError → bekleme süresini 1 sn'den 30 sn'ye kadar ikiye katla
        gönderecek bir şey yoksa: 0,2 sn uyu
```

Senkron (`redis.Redis`, `time.sleep`): publisher'da heartbeat yok, async'e
gerek yok. Zaman ölçümü `time.monotonic()`: duvar saati geri giderse
etkilenmez.

`--once`: Bir kez süpür, outbox'ı boşalt, çık.

## 5. Zaman sabitleri (ezberle)

| Sabit | Değer | Nerede? |
|---|---|---|
| Lease TTL | 30 sn | `REPLAY_LEASE_SECONDS` |
| Heartbeat | 10 sn (TTL/3) | `Worker` |
| `XAUTOCLAIM` min idle | 60 sn | `Worker.serve` |
| `XREADGROUP` block | 1 sn | `Worker.serve` |
| Sweeper grace | 60 sn | `Publisher` |
| Sweep aralığı | 15 sn | `Publisher.serve` |
| Publisher poll | 0,2 sn | `Publisher.serve` |

**Neden claim (60) > TTL (30)?** Mesaj devralındığında lease'in çoktan bitmiş
olması için. Tersi olsaydı devralan worker çoğu zaman `BUSY` alır, mesajı
onaylar ve run sweeper'a kalırdı.

## 6. Tekrar nasıl zararsız oluyor? (I8)

Aynı mesaj 3 kez gelirse:

1. Birinci worker lease alır, run'ı bitirir → `WORKED`.
2. İkinci (aynı anda) → lease canlı → `BUSY`.
3. Üçüncü (sonra) → `start_run`: durum `succeeded` → `DONE`.

LLM 2 kez çağrılır (scenario'nun 2 turu), fazlası değil.
`test_i8_same_message_three_times_runs_once` bunu `CountingLLM` ile sayıyor.

**Hafta 8:** publisher 5 saniyede bir `sample_health` ile outbox gecikmesi, DLQ
ve bekleyen onayları ölçer. Yalnız Postgres'e sorar; Redis kapalıyken de sayı
gelir. Mesajda ayrıca `traceparent` taşınır; işleyişi etkilemez
([Bölüm 19](19_gozlemlenebilirlik.md)).

## Kendin yaz

1. `publish_batch`'i ezberden yaz. `send`'in yeri neden `SELECT` ile
   `UPDATE` arası?
2. `sweep_orphans`'ın SQL'ini yaz; üç koşulu gerekçelendir.
3. Deney (`week4_mimari.md`): `docker stop replay-redis`, run oluştur,
   publisher loguna bak, `docker start replay-redis`, run'ın işlendiğini gör.
4. `redis-cli` ile incele:
   ```
   XLEN replay:runs
   XINFO GROUPS replay:runs
   XPENDING replay:runs workers
   XINFO CONSUMERS replay:runs workers
   ```

## Sorular

1. Publisher `UPDATE`'ten sonra, `send`'den önce çağırsaydık (önce işaretle,
   sonra gönder) hangi garanti değişirdi?
2. Sweeper olmasaydı hangi senaryoda run sonsuza kadar `pending` kalırdı?
3. Worker mesajı onayladı ama run'ı bitirmeden öldü (`BUSY` sonrası diyelim).
   Run nasıl kurtulur?
4. Outbox'ı neden temizlemiyoruz? Bunun bedeli ne?
5. Redis tamamen silinse (veri dahil) ne kaybedilir?

<details><summary>Cevaplar</summary>

1. At-most-once olurdu: işaretleyip gönderemeden çökersek mesaj kaybolur.
   Tekrar yerine kayıp, bizim için kabul edilemez (I7).
2. Redis mesajı XADD'den sonra kaybederse (ör. fsync'ten önce yeniden
   başlarsa): outbox satırı "gönderildi" işaretli, kimse tekrar göndermez,
   kuyrukta mesaj yok. Sweeper `updated_at` eski ve lease yok diye bunu
   yakalar.
3. Mesaj artık PEL'de değil. Lease bittikten ve grace (60 sn) geçtikten sonra
   sweeper run'ı yeniden duyurur.
4. Geçmiş için ve basitlik için (Hafta 10 öncesi temizlenecek). Bedeli: tablo
   büyür. Kısmi index (`WHERE published_at IS NULL`) publisher'ı hızlı tutar,
   ama sweeper'ın `outbox_run` indeksi ve disk büyür.
5. Bekleyen mesajlar ve PEL. Ama doğru bir şey kaybolmaz: Postgres'te her şey
   var. `ensure_group` grubu yeniden kurar, sweeper sahipsiz run'ları 60 sn
   içinde yeniden duyurur. Sadece gecikme olur.

</details>
