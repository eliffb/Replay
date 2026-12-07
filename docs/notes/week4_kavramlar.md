# Hafta 4 notları: kavramlar

Kodun anlatımı: [week4_mimari.md](week4_mimari.md).

## Dual-write problemi

Bir işlem iki ayrı sisteme (Postgres ve Redis) yazıyorsa, ikisini kapsayan bir
transaction yoktur. Arada çökersen:

| Sıra | Arada çökünce |
|---|---|
| Önce Postgres, sonra Redis | Run var ama kimseye haber verilmedi: run unutulur |
| Önce Redis, sonra Postgres | Worker'a var olmayan bir run haber verildi |

## Transactional outbox

Mesajı Redis'e değil, **aynı transaction içinde** Postgres'teki `outbox`
tablosuna yaz. Ayrı bir **publisher** bu satırları okuyup Redis'e gönderir,
sonra "gönderildi" diye işaretler.

```
transaction: runs + events(RunCreated) + outbox   ← ya hepsi ya hiçbiri
publisher:   outbox'tan oku → XADD → published_at yaz
```

Publisher `XADD`'den sonra, işaretlemeden önce ölürse mesaj **tekrar**
gönderilir. Hiç gönderilmemesi imkânsız, iki kez gönderilmesi mümkündür.

## Teslim garantileri

| Terim | Anlamı |
|---|---|
| **At-most-once** | En fazla bir kez: kaybolabilir, tekrarlanmaz |
| **At-least-once** | En az bir kez: kaybolmaz, tekrarlanabilir (bizimki) |
| **Exactly-once** | Tam bir kez. Ağ üzerinden teslimde pratikte yok; **etkiyi** tek yaparsın |
| **Idempotent tüketici** | Aynı mesajı kaç kez işlesen sonuç aynı (I8) |

Kural: **teslim** at-least-once, **etki** tek. Tekrarı tüketici eler (bizde
lease ve event log).

## Redis Streams

Sona ekleme yapılan, kalıcı bir mesaj listesi.

| Komut | Ne yapar? |
|---|---|
| `XADD` | Stream'e mesaj ekle |
| `XREADGROUP` | Grup adına, henüz kimseye verilmemiş mesajları al |
| `XACK` | "Bu mesajla işim bitti" |
| `XPENDING` | Verilmiş ama onaylanmamış mesajlar |
| `XAUTOCLAIM` | Uzun süredir onaylanmamış mesajı devral (sahibi muhtemelen öldü) |

- **Consumer group:** Birden çok worker aynı stream'i **paylaşır**; her mesaj
  gruptaki tek bir tüketiciye verilir.
- **Pending Entries List (PEL):** Verilip onaylanmamış mesajlar. Worker ölürse
  mesajı burada kalır, kaybolmaz.

## Lease (kira)

"Bu run'ın **şu ana kadar** sahibi benim" kaydı. Süresi dolar.

- **Heartbeat:** Çalışırken süreyi düzenli uzatmak (TTL/3'te bir).
- Worker ölürse heartbeat durur, lease kendiliğinden biter, başka worker alır.
- Kilit (lock) ile farkı: kilit sahibi ölünce de takılı kalabilir. Lease
  **zamanla** kendini temizler.

## Fencing token

Lease her alınışında bir artan sayı. Her yazma "benim numaram hâlâ geçerli mi?"
diye sorar.

```
A lease alır (token 1) → A donar (GC, SIGSTOP, uyku)
lease biter → B alır (token 2) → B yazar
A uyanır, token 1 ile yazmaya çalışır → reddedilir
```

Lease tek başına yetmez: donan worker lease'inin bittiğini **bilemez**. Fencing
token kontrolü yazmanın yapıldığı yerde (veritabanında, aynı transaction'da)
olduğu için A'nın ne düşündüğü önemsizdir.

## Zombi worker

Öldü sanılan ama aslında yaşayan worker. Uzun bir duraklama sonrası uyanır ve
işine devam etmeye çalışır. I3 tam bunun için var.

## Sweeper

Periyodik "süpürücü": bitmemiş, sahibi olmayan ve bir süredir dokunulmamış
run'ları bulup yeniden duyurur. Tüm kayıp senaryolarının son güvencesi:
Redis mesajı kaybetti, worker onaylayıp öldü, kimse okumadı.

## Saat kayması (clock skew)

Makinelerin saatleri birebir aynı değildir. Lease süresi worker'ın saatiyle
hesaplanıyorsa ve saatler TTL'den fazla kaymışsa iki worker kendini sahip
sanabilir. Çözüm: NTP, yeterli pay ve her durumda fencing.

## Değişmezler (invariant)

| | Kural | Nerede test ediliyor |
|---|---|---|
| I3 | Eski worker'ın yazısı reddedilir | `test_i3_zombie_worker_cannot_write_after_takeover` |
| I7 | Outbox mesaj kaybetmez | `test_i7_redis_down_loses_nothing`, `test_publisher_killed_after_sending_loses_nothing` |
| I8 | Tekrarlanan mesaj tek etki | `test_i8_same_message_three_times_runs_once` |

## Okuma / izleme (plandan)

- Redis Streams dokümanı: <https://redis.io/docs/latest/develop/data-types/streams/>
- Martin Kleppmann, "How to do distributed locking":
  <https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html>
  (fencing token'ın çıktığı yazı)
- Brandur, "Transactionally Staged Job Drains in Postgres":
  <https://brandur.org/job-drain>
- Brandur, "Postgres Job Queues & Failure By MVCC":
  <https://www.brandur.org/postgres-queues>
- *Designing Data-Intensive Applications*, Bölüm 8 (dağıtık sistemlerin
  sorunları: saatler, duraklamalar, "gerçek" çoğunluk kararıdır)

Her kaynaktan ne öğrenmen gerektiği: [week4_okumalar.md](week4_okumalar.md).

## Günlük sorusu (plandan)

"Redis'e nerede güvenmedim, lease'in kaynağı neden Postgres?"

## Mülakat soruları

1. Dual-write problemi nedir? Outbox nasıl çözer?
2. Exactly-once teslim neden pratikte yok? Biz ne yapıyoruz?
3. Lease ile kilit farkı ne? Lease süresi kısa/uzun olursa ne olur?
4. Fencing token olmadan lease neden yetmez? Örnek ver.
5. Worker run'ı işlerken mesajı `XAUTOCLAIM` ile başkası alırsa ne olur?
6. Redis tamamen giderse sistem ne kaybeder?
7. Heartbeat neden event loop'u bloklayan kodla birlikte çalışmaz?
