# Rehber 09: Lease ve fencing token

`store/leases.py`. Birden çok worker'ın aynı run'a aynı anda yazmasını
engelleyen 100 satır. Kavramlar için `week4_kavramlar.md` ve Kleppmann notu
(`week4_okumalar.md`).

## 1. Tablo

```sql
leases(run_id uuid PRIMARY KEY REFERENCES runs,
       worker_id text, fencing_token bigint, expires_at timestamptz)
```

Run başına **tek satır**, sonsuza kadar. Lease bitince satır silinmez, çünkü
`fencing_token` sayacı orada yaşıyor ve hep artmalı.

Hafta 8'de iki sütun eklendi: `released` (işini bitirip mi bıraktı?) ve
`taken_over_from` (bırakmadıysa kimden devralındı?). Yalnız gözlem içindir;
sahiplik kararını etkilemez ([Bölüm 19](19_gozlemlenebilirlik.md)).

## 2. Dört fonksiyon

### `acquire`: tek SQL'de "boşsa al, sayacı artır"

```sql
INSERT INTO leases (run_id, worker_id, fencing_token, expires_at)
VALUES (:run_id, :worker_id, 1, :now + ttl)
ON CONFLICT (run_id) DO UPDATE
    SET worker_id = EXCLUDED.worker_id,
        fencing_token = leases.fencing_token + 1,
        expires_at = EXCLUDED.expires_at
    WHERE leases.expires_at <= :now          -- yalnız süresi dolmuşsa
RETURNING fencing_token
```

| Durum | Sonuç |
|---|---|
| Satır yok (ilk kez) | INSERT, token 1 |
| Satır var, süresi dolmuş | UPDATE, token +1 |
| Satır var, canlı | `WHERE` yanlış → hiçbir şey olmaz, `RETURNING` boş → `None` (BUSY) |
| Run yok | Foreign key hatası → `RunNotFoundError` (MISSING) |

**Neden tek SQL?** "Oku, boşsa yaz" iki adım olsaydı iki worker ikisi de
"boş" okuyup ikisi de yazabilirdi. `INSERT ... ON CONFLICT DO UPDATE`
**atomik**: Postgres çakışan satırı kilitler, ikinci worker birincinin
bitmesini bekler ve sonra `WHERE`'i yeni değerle değerlendirir.

`EXCLUDED`: Eklenmeye çalışılan (reddedilen) satırın değerleri.

### `renew`: heartbeat

```sql
UPDATE leases SET expires_at = :now + ttl
WHERE run_id = :id AND fencing_token = :token AND expires_at > :now
RETURNING 1
```

Yalnız **kendi token'ın** ve **hâlâ canlıysa** uzatır. `False` dönerse lease
gitmiş: ya süre dolmuş ya başkası almış. Ölü bir lease'i geri canlandırmaz;
bu önemli, yoksa devralan worker'la çakışırdık.

### `release`

```sql
UPDATE leases SET expires_at = :now WHERE ... fencing_token = :token AND expires_at > :now
```

Satırı silmez, süreyi "şimdi" yapar. Başkası hemen alabilir, token korunur.

### `check`: fencing

```sql
SELECT 1 FROM leases
WHERE run_id = :id AND fencing_token = :token AND expires_at > :now
FOR SHARE
```

`record_event` her yazmadan önce, **aynı transaction'da** çağırır. Satır
yoksa `LeaseLostError`.

## 3. `FOR SHARE`: neden şart?

Senaryo `FOR SHARE` olmadan:

```
A: BEGIN; check → lease geçerli (token 1)
                                        B: acquire → süre dolmuş, token 2 (COMMIT)
                                        B: event yazar
A: event yazar → COMMIT          ← iki sahip üst üste yazdı!
```

`FOR SHARE` ile: A'nın transaction'ı lease satırında **paylaşımlı kilit**
tutar. B'nin `acquire`'ı (UPDATE) **özel kilit** ister ve A'nın COMMIT'ini
bekler. Yani devralma, A'nın yazması bitene kadar gerçekleşemez. Birden çok
`check` aynı anda `FOR SHARE` tutabilir (birbirini engellemez).

## 4. Fencing token: zombi senaryosu (I3)

```
t=0   A acquire → token 1, 30 sn
t=1   A LLM'e gidiyor... process donuyor (GC, SIGSTOP, VM duraklaması)
t=31  lease bitti
t=32  B acquire → token 2; RunStarted'dan devam, event'ler yazıyor
t=40  A uyanıyor, LLM cevabıyla LlmResponded yazmaya çalışıyor
      record_event → check(token=1) → satırda token 2 → LeaseLostError
      A: Outcome.LOST, hiçbir şey yazılmadı
```

**Neden lease tek başına yetmez?** A dondu, lease'inin bittiğini **bilemez**.
Uyanınca kendini hâlâ sahip sanır. Kontrol A'nın kafasında değil,
**yazmanın yapıldığı yerde** (veritabanında) olduğu için A'nın ne düşündüğü
önemsiz.

Test: `test_i3_zombie_worker_cannot_write_after_takeover`. `FrozenLLM`
cevabı tutar (A'yı dondurur), `FakeClock.advance` zamanı 31 sn ileri sarar,
B devralır, sonra A serbest bırakılır ve yazamadığı doğrulanır.

## 5. Zaman nereden geliyor?

`now` her zaman **çağıranın** `Clock`'undan. Yani lease süresini worker'ın
saati belirliyor. Saatler TTL'den fazla kayarsa iki worker kendini sahip
sanabilir. Fencing doğruluğu korur, ama verimlilik bozulur. Kleppmann'ın
ilkesi: zamanlama yalnız hızı etkilesin, doğruluğu asla.

(Alternatif: `now()` yerine Postgres'in saatini kullanmak. O zaman testler
zamanı ileri saramazdı. Bilinen sınır olarak not edildi.)

## Kalan açık

Hafta 5'ten beri tool claim'i de fencing token kontrol ediyor: lease'ini
kaybetmiş worker yeni bir tool **başlatamaz**. Ama claim'i aldıktan **sonra**
donan worker uyanınca tool'u yine çalıştırır; dış etkiyi fencing durduramaz.
Devralan worker bu satırı `RUNNING` görüp `UNKNOWN` politikasını uygular; kalan
risk için dış servisin idempotency key kabul etmesi gerekir (Bölüm 16).

## Kendin yaz

1. `acquire`'ın SQL'ini ezberden yaz. Dört durumu (yok, dolmuş, canlı, run
   yok) kâğıtta tek tek izle.
2. `check`'ten `FOR SHARE`'i sil, testleri çalıştır. Kırılan oldu mu? Neden
   (olmayabilir: yarış penceresi çok dar)? Bu, "testin geçmesi doğruluğun
   kanıtı değildir" dersidir.
3. `check`'i tamamen devre dışı bırak (`return`). Hangi 3 test kırılıyor?

## Sorular

1. `release` neden satırı silmiyor?
2. `renew` neden süresi dolmuş lease'i uzatmıyor?
3. Heartbeat süresi neden TTL/3?
4. TTL çok kısa (2 sn) veya çok uzun (10 dk) olursa ne olur?
5. Lease neden Redis'te değil Postgres'te?

<details><summary>Cevaplar</summary>

1. Silerse bir sonraki `acquire` INSERT yapar ve token 1'den başlar. Eski
   token-1 sahibi (zombi) tekrar geçerli sayılırdı. Sayaç hep artmalı.
2. Dolmuşsa başka bir worker almış olabilir. Uzatmak devralan worker'la çakışma
   yaratır. Kaybedilen lease kaybedilmiştir.
3. İki heartbeat kaçsa bile lease yaşasın diye: ağdaki veya veritabanındaki
   kısa bir aksaklık hemen sahipliği kaybettirmesin.
4. Kısa: Normal bir duraklama (GC, yavaş sorgu) lease'i kaybettirir, işler
   gereksizce el değiştirir. Uzun: Ölen worker'ın run'ı uzun süre kimse
   tarafından alınamaz. Doğruluk her iki durumda da fencing ile korunur;
   etkilenen verimlilik.
5. Token kontrolünün event yazmayla **aynı transaction'da** yapılması gerekiyor.
   Redis'teki bir kilit Postgres transaction'ına katılamaz. Ayrıca Redis
   failover'da veri kaybedebilir (Kleppmann'ın Redlock eleştirisi).

</details>
