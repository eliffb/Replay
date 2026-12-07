# Hafta 4 okuma notları

Her kaynak için: **ne öğrenmelisin**, **ana fikirler**, **bizim kodda nerede**,
**bizim farkımız** ve **kendini sına** soruları.

Kavramların kısa tanımları: [week4_kavramlar.md](week4_kavramlar.md).

| Kaynak | Bu hafta neden? |
|---|---|
| Kleppmann, *How to do distributed locking* (2016) | Lease neden yetmez, fencing token neden şart |
| Brandur, *Transactionally Staged Job Drains in Postgres* (2017) | Outbox'ın ta kendisi |
| Brandur, *Postgres Job Queues & Failure By MVCC* (2015) | Neden kuyruğu Postgres'te değil Redis'te tutuyoruz |
| Redis Streams dokümanı | Consumer group, PEL, `XAUTOCLAIM` |
| DDIA Bölüm 8 | Hepsinin altındaki teori: ağ, saat, duraklama |

---

## 1. Kleppmann: How to do distributed locking

<https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html>

### Öğrenmen gereken
- Kilidin **iki ayrı amacı** olduğunu ve seçimin buna göre yapıldığını.
- **Lease + duraklama** senaryosunu adım adım anlatabilmeyi.
- Fencing token'ı **kimin** kontrol ettiğini: istemci değil, **depolama**.
- "Zamanlama **liveness**'ı etkileyebilir, **safety**'yi asla" ilkesini.

### Ana fikirler
**Kilit neden?**

| Amaç | Kilit bozulursa | Öneri |
|---|---|---|
| Verimlilik (aynı işi iki kez yapma) | Küçük maliyet: fazladan hesaplama, çift e-posta | Tek Redis yeter |
| Doğruluk (paylaşılan veri bozulmasın) | Veri bozulur, kaybolur | Konsensüs sistemi (ZooKeeper) veya transaction'ı sağlam bir veritabanı **+ fencing** |

**Bozuk senaryo** (kilit servisi kusursuz olsa bile):
1. İstemci 1 lease alır.
2. İstemci 1 uzun süre durur. Sebep GC olabilir; sayfa hatası, yavaş disk, CPU
   sıkışması ya da `SIGSTOP` de aynı etkiyi yapar.
3. Lease biter. İstemci 2 kilidi alır, dosyaya yazar.
4. İstemci 1 uyanır, lease'inin bittiğini **bilmeden** yazar ve 2'nin işini ezer.

Yazmadan hemen önce "lease'im duruyor mu?" diye bakmak işe yaramaz: duraklama
kontrol ile yazma **arasına** düşebilir. Ağ gecikmesi de aynı etkiyi yapar.
GitHub'da paketlerin yaklaşık 90 sn geciktiği bir olay örnek olarak veriliyor.

**Fencing token:** Kilit servisi her verişte artan bir sayı verir (33, 34...).
Depolama, gördüğü en büyük token'ı hatırlar ve daha küçüğüyle gelen yazmayı
reddeder.

**Redlock eleştirisi:**
- Redlock'un rastgele değeri sıralı değil, bu yüzden fencing token üretemiyor.
- Güvenliği zamanlama varsayımlarına dayanıyor: saat atlamaz, ağ gecikmesi ve
  duraklamalar TTL'e göre kısadır. Redis anahtar süresi duvar saatiyle
  (`gettimeofday`) hesaplanır, monotonik saatle değil. Saat ileri atlarsa iki
  istemci aynı anda kilidi tuttuğunu sanabilir.
- Sonuç: Redlock verimlilik için gereğinden ağır, doğruluk için yeterince
  güvenli değil.

Redis'in yaratıcısı antirez bir cevap yazdı (antirez.com/news/101). Kleppmann
"iyi noktaları var ama sonuçlarımın arkasındayım" diyor.

### Bizim kodda
- Bizim ihtiyacımız **doğruluk**: event log bozulmamalı. Bu yüzden lease
  Redis'te değil, Postgres'te ([leases.py](../../src/replay/store/leases.py)).
- Kleppmann'ın "depolama token'ı kontrol eder" dediği yer:
  `record_event` → `leases.check`. Kontrol, yazmayla **aynı transaction**'da
  yapılıyor.
- 4 adımlık senaryonun bire bir testi:
  `test_i3_zombie_worker_cannot_write_after_takeover`. Orada `FrozenLLM`
  duraklamayı, `clock.advance` da lease'in bitmesini oynuyor.

### Bizim farkımız
- Kleppmann'da depolama "en büyük token'ı" saklıyor. Bizde `leases` satırı
  hep son token'ı tutuyor ve yazma **eşitlik** arıyor (`fencing_token = %s`).
  Token yalnızca artabildiği için ikisi aynı sonucu verir.
- Zamanlama bizde de var (`expires_at`, worker saati), ama yalnızca liveness'ı
  etkiliyor:
  - Saati ileride olan bir worker lease'i **erken** alabilir. Eski sahip
    `LOST` olur ve iş yavaşlar, ama veri bozulmaz.
  - Saati geride olan bir zombi "lease'im duruyor" sanabilir. Başkası
    devraldıysa token değişmiştir ve yazması yine reddedilir.
- **Açık kalan:** Fencing yalnızca **bizim veritabanımızı** korur. Zombi,
  dışarıdaki bir sisteme (e-posta, ödeme) tool üzerinden hâlâ istek
  gönderebilir. O sistemler token'ımızı bilmez. Hafta 5'in konusu tam bu.

### Kendini sına
1. Verimlilik kilidi ile doğruluk kilidinin farkı ne? Bizimki hangisi?
2. Yazmadan hemen önce "lease'im var mı?" diye bakmak neden yetmez?
3. Bizde lease'in bittiğine bakan iki saat var: worker'ın saati ve lease
   satırındaki `expires_at`. Hangisi yanlış olursa veri bozulur? (İpucu: hiçbiri.)
4. Tool bir ödeme API'sini çağırıyorsa fencing token onu korur mu?

---

## 2. Brandur: Transactionally Staged Job Drains in Postgres

<https://brandur.org/job-drain>

### Öğrenmen gereken
- İşi transaction'ın **içinde** de **dışında** da kuyruğa atmanın ayrı ayrı
  neden bozuk olduğunu.
- "Tabloya yaz, sonra ayrı bir süreçle boşalt" desenini. Bunun adı
  *transactional outbox* ya da *staged jobs*.
- Bu desenin neden **at-least-once** verdiğini.

### Ana fikirler
| Ne zaman kuyruğa atılır | Sorun |
|---|---|
| Transaction içinde | İş commit'ten önce çalışır, veriyi göremez. Rollback olursa hiçbir zaman başaramaz |
| Commit'ten sonra | Arada çökersen iş kaybolur. Daha seyrek ama **fark edilmez**, o yüzden daha sinsi |

Sidekiq'in "after-commit hook kullan" önerisi için yazının yorumu: bir sorunu
çözüp diğerini getiriyor.

**Çözüm:**
- `staged_jobs (id bigserial, job_name text, job_args jsonb)` tablosuna iş
  verisiyle **aynı transaction**'da yazılır. Rollback olursa iş de kaybolur,
  commit'ten önce de kimse görmez.
- Tek bir enqueuer döngüsü çalışır. Bir kilitle tek kopya olarak tutulur.
  Döngü `REPEATABLE READ` transaction'ında şunları yapar: `id` sırasıyla bir
  parti seçer, Sidekiq'e gönderir, `DELETE WHERE id <= son_id` ile siler. İş
  yoksa üstel bekleme yapar.
- Gönderip silmeden önce ölürse aynı işler yeniden gönderilir:
  "At least once delivery semantics are guaranteed."

### Bizim kodda
| Brandur | Bizde |
|---|---|
| `staged_jobs` | `outbox` ([0004](../../migrations/0004_outbox_and_leases.sql)) |
| İş verisiyle aynı transaction | `create_run`: runs + RunCreated + outbox |
| Enqueuer | `publish_batch` + `replay publisher` |
| Sidekiq | Redis Streams (`XADD`) |
| Gönder, sonra sil | Gönder, sonra `published_at` yaz |
| "Gönderip ölürse tekrar" | `test_publisher_killed_after_sending_loses_nothing` |

### Bizim farkımız
- **Silmiyoruz, işaretliyoruz:**
  - Kazanç: Sweeper "bu run'ı yakın zamanda duyurdum mu?" diye bakabiliyor,
    hata ayıklarken geçmiş elde kalıyor.
  - Bedel: Tablo büyüyor. Temizlik işi gerekecek.
- **Tek enqueuer yerine `FOR UPDATE SKIP LOCKED`:**
  - Birden çok publisher aynı anda çalışabiliyor.
  - Seçtiğimiz satırları kilitleyip **id listesiyle** güncellediğimiz için
    `REPEATABLE READ`'e de ihtiyacımız yok. Brandur `id <= son_id` ile
    sildiği için aynı satırları gördüğünden emin olmak zorunda.
- Ortak zayıflık: Dış sisteme (Redis) gönderirken Postgres transaction'ı açık
  kalıyor. Redis yavaşlarsa transaction da uzar.

### Kendini sına
1. "Önce commit, sonra Redis" neden "daha sinsi" bir hata?
2. Brandur neden `REPEATABLE READ` kullanıyor, biz neden kullanmıyoruz?
3. Tekrar gönderilen bir mesaj bizde neden zararsız?

---

## 3. Brandur: Postgres Job Queues & Failure By MVCC

<https://www.brandur.org/postgres-queues>

### Öğrenmen gereken
- **MVCC** ve **dead tuple** kavramlarını.
- Açık kalan **tek bir** uzun transaction'ın sıcak bir tabloyu nasıl
  yavaşlattığını.
- İş kuyruğunu doğrudan Postgres'te tutmanın bu yüzden neden riskli olduğunu.

### Ana fikirler
- **Olay:** Postgres'teki iş kuyruğu 10.000 işe kadar birikti. Worker'lar
  sağlıklı görünüyordu. Sebep: başka bir ekibin analiz için **açık bıraktığı**
  bir transaction. O sonlandırılınca kuyruk hemen eridi.
- **Mekanizma:**
  1. MVCC'de `DELETE` satırı silmez, "şu transaction'dan sonra görünmez" diye
     işaretler. Bu eski kopyalara **dead tuple** denir.
  2. `VACUUM` bir kopyayı ancak onu görebilecek açık transaction kalmayınca
     temizleyebilir. Eski bir transaction açık kaldıkça temizlik durur.
  3. Index, satırın görünür olup olmadığını bilmez. Her aramada ölü kayıtları
     tek tek tabloda açıp reddetmek gerekir.
  4. Deneyin sonunda her kilit denemesi yaklaşık 100.000 görünmez kayıttan
     geçiyordu. Kilit süresi yaklaşık 15 kat arttı. Bitirilen her iş bir
     sonrakini zorlaştırdı ve kuyruk geri dönülemez şekilde büyüdü.
- **Öneriler:**
  - Arama ölü kayıtların ilerisinden başlasın.
  - Toplu kilitleme yapılsın.
  - İşler bir `pending_jobs` tablosundan **toplu olarak Redis'e** aktarılsın.
    Bu, 2. kaynaktaki desenin ta kendisi.
  - Belli bir süreyi aşan transaction'ları sonlandıran bir gözetmen kullanılsın.
  - Veritabanı ekipler arasında paylaşılmasın.

### Bizim kodda
- ADR-004'te "Postgres polling yerine Redis" kararının **performans**
  gerekçesi bu yazıda.
- Ama sorun bizde tamamen yok olmadı. Sıcak tablolarımız var:
  - `outbox`: Her mesajda bir `UPDATE` var. Kısmi index
    `WHERE published_at IS NULL` aramayı küçük tutuyor, ama ölü kopyalar yine
    oluşuyor.
  - `leases`: Her heartbeat'te bir `UPDATE` var.
  - `runs`: Her event'te `last_seq` güncelleniyor.
- Uzun açık bir transaction bu tabloların hepsini şişirir.

### Kendini sına
1. Dead tuple nedir, neden hemen silinmez?
2. Açık bir transaction neden **başka** tablolardaki temizliği de durdurur?
3. Projede uzun transaction'lara karşı hangi Postgres ayarlarını koyardın?
   (`idle_in_transaction_session_timeout`, `statement_timeout`, izleme)

---

## 4. Redis Streams dokümanı

<https://redis.io/docs/latest/develop/data-types/streams/>,
[XREADGROUP](https://redis.io/docs/latest/commands/xreadgroup/),
[XAUTOCLAIM](https://redis.io/docs/latest/commands/xautoclaim/)

### Öğrenmen gereken
- `XREAD` ile `XREADGROUP` farkını.
- `>` ve `0` ID'lerini.
- PEL'i, `XACK`'i, `XAUTOCLAIM`'i.
- Teslim sayacını ve zehirli mesajı.
- Redis'in kalıcılık sınırlarını.

### Ana fikirler
- **Stream:** Sona eklenen bir log. Her kayıt alan-değer çiftlerinden oluşur.
  ID'si `<milisaniye>-<sıra>` biçimindedir ve hep artar.
- **XREAD:** Herkes her mesajı görür (yayın).
- **XREADGROUP:** Gruptaki her mesaj **tek** tüketiciye gider. İş paylaşımı
  bununla yapılır.
- **Grup:**
  - Grubun bir `last_delivered_id`'si vardır.
  - Tüketici adlarını istemci verir ve bu adlar benzersiz olmalıdır.
  - Gruptaki tüketiciler ilk okumada otomatik oluşur.
- **ID'ler:**
  - `>`: Henüz hiç kimseye verilmemiş mesajlar.
  - `0`: **Bana** verilmiş ama onaylamadığım mesajlar. Yeni mesaj döndürmez.
  - Dokümanın önerdiği kurtarma sırası: önce `0` ile kendi yarım işlerini
    bitir, sonra `>`'ye geç.
- **PEL ve XACK:** Verilen her mesaj `XACK` edilene kadar PEL'de kalır.
  `NOACK` ile okuma, mesaj kaybını kabul etmek demektir.
- **XAUTOCLAIM:**
  - Belirtilen süreden uzun süredir onaylanmamış mesajları çağıran tüketiciye
    devreder.
  - Cevabın üç parçası vardır: sonraki imleç, devralınan mesajlar, silinmiş
    ID'ler. İmleç `0-0` dönerse PEL baştan sona tarandı demektir.
  - Silinmiş (trim edilmiş) mesajları devralmaz. PEL'den çıkarır ve raporlar.
- **Teslim sayacı:** Her yeniden teslimde artar. Sürekli tüketiciyi çökerten
  mesajın (**poison message**) sayacı yükselir. Doküman bu durumda mesajı
  başka bir stream'e taşıyıp yöneticiyi uyarmayı öneriyor: **dead letter**.
- **Kalıcılık:**
  - Replikasyon asenkron, bu yüzden failover'dan sonra "bir şey eksik
    olabilir".
  - Mesajlar önemliyse AOF güçlü bir `fsync` ayarıyla kullanılmalı.
  - Doküman açıkça yazıyor: genel durumda exactly-once elde edemezsin. Önce
    işle, sonra `XACK` yap; tüketici idempotent olsun.

### Bizim kodda
- [streams.py](../../src/replay/queue/streams.py):
  - `read_new` = `XREADGROUP ... >`
  - `claim_stale` = `XAUTOCLAIM`
  - `ack` = `XACK`
  - `ensure_group` = `XGROUP CREATE ... MKSTREAM`
- "Önce işle, sonra XACK" kuralı `Worker._handle` içinde uygulanıyor.
- Failover'da mesaj kaybolabileceği için **sweeper** var. Doğruluk Redis'e
  bağlı değil.
- `compose.yaml`'da `--appendonly yes` açık.

### Bizim farkımız / eksiklerimiz
- **`0` ile kendi yarım işlerimizi okumuyoruz.** Tüketici adı `makine-pid`.
  Yeniden başlayan process'in adı yeni olduğu için eski adın PEL'i boşta
  kalıyor. O mesajları 60 sn sonra `XAUTOCLAIM` ile devralıyoruz.
- **Ölü tüketici adları gruptan silinmiyor** (`XGROUP DELCONSUMER`). Uzun
  vadede birikir.
- **Teslim sayacını kullanmıyoruz.** Zehirli mesaj sonsuza kadar döner. Senin
  makinende eski 5 bozuk run'ın sürekli yeniden duyurulması bunun bir örneği.
  Hafta 5'te DLQ ile çözülecek.
- `XAUTOCLAIM`'i hep `0`'dan ve `COUNT 1` ile çağırıyoruz. PEL küçükken sorun
  değil, büyükse imleçle devam etmek gerekir.
- Kullandığımız Redis 7. Redis 8.4'teki `XREADGROUP ... CLAIM` seçeneği
  devralmayla okumayı tek çağrıda yapıyor.

### Kendini sına
1. `XREADGROUP` ile `>` ve `0` ne döndürür?
2. Worker `XACK`'ten hemen önce ölürse mesaj ne olur? Kim, ne zaman alır?
3. Redis failover sırasında 10 mesaj kaybolursa sistemimizde ne olur?
4. Teslim sayacı 50 olan bir mesaj sana ne anlatır?

---

## 5. DDIA Bölüm 8: The Trouble with Distributed Systems

Kitap; bu notu yazarken açamadım. Aşağıdaki özet kitabın genel bilgisinden,
bölümü okurken kontrol et.

### Öğrenmen gereken
- **Kısmi hata (partial failure):** Bir parça bozulurken diğerleri çalışmaya
  devam eder ve hangisinin bozulduğunu kesin bilemezsin.
- **Güvenilmez ağ:** Cevap gelmeyince, isteğin mi kaybolduğunu, karşı tarafın
  mı öldüğünü, cevabın mı geciktiğini ayırt edemezsin. Timeout yalnızca
  tahmindir.
- **Güvenilmez saatler:**
  - Duvar saati (time-of-day) NTP ile geri ya da ileri atlayabilir.
  - Monotonik saat yalnızca süre ölçmek içindir.
  - Makineler arasındaki saat farkına **skew** denir.
  - Sıralamayı saat damgasına bırakmak tehlikelidir.
- **Process duraklamaları:** GC, sanal makine askıya alınması, disk, swap.
  Kod her satırda dakikalarca durmuş olabilir ve bunu bilmez.
- **Gerçeği çoğunluk belirler:** Tek bir düğüm kendi durumuna (ör. "lider
  benim", "kilit bende") güvenemez. Kleppmann'ın fencing örneği bu bölümde.
- **Sistem modelleri:**
  - Zamanlama: senkron, kısmen senkron, asenkron.
  - Hata: çök-dur (crash-stop), çök-dön (crash-recovery), Bizans.
- **Safety ve liveness:** "Kötü bir şey asla olmaz" ile "iyi bir şey
  sonunda olur" farkı.

### Bizim kodda
- **Duvar saati:**
  - `Clock.now()` duvar saati. Lease süresi buna dayanıyor.
  - Heartbeat aralığı ise `asyncio.sleep` ile ölçülüyor ve bu monotonik.
- **Kısmi hata:** Redis kapalıyken Postgres çalışıyor. Outbox bu sayede
  hiçbir şey kaybetmiyor.
- **Model ve hedefler:**
  - Hata modelimiz çök-dön: worker ölür ve geri gelir.
  - Safety hedeflerimiz I3 ve I8, liveness hedefimiz I5.

### Kendini sına
1. Duvar saati ile monotonik saatin farkı ne? Lease süresini hangisiyle
   ölçmek isterdin? Makineler arası hangisi anlamlı?
2. I3 bir safety mi, liveness mi özelliği? I5 hangisi?

---

## Hepsini birleştiren fikir

1. **Mesaj bir ipucudur, gerçek veritabanındadır.** Redis kaybedebilir,
   geciktirebilir, tekrarlayabilir. Bunların hiçbiri doğruluğu bozmaz.
2. **Teslim at-least-once, etki tek.** Tekrarı tüketici eler.
3. **Sahiplik zamanla biter, doğrulama yazmanın yapıldığı yerde olur.**
   Lease + fencing token, kontrol aynı transaction'da.
4. **Zamanlama yalnızca hızı etkilesin, doğruluğu asla.**
5. **Hafta 5'e kalan açık:** Fencing veritabanımızı korur ama dış dünyaya
   giden tool çağrılarını korumaz.

## Günlük sorusu

"Redis'e nerede güvenmedim, lease'in kaynağı neden Postgres?"
Bu notu bitirdikten sonra bu soruya kendi cümlelerinle 5-6 satır yaz.
