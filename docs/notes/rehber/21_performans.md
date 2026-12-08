# Rehber 21: Yük testi ve eşzamanlılık

`loadtests/`, `worker/main.py` (slotlar), `serve_all` (`worker/runner.py`),
`connection()` (`routes.py`). Kavramlar:
[week10_kavramlar.md](../week10_kavramlar.md), sayılar:
[README](../../../README.md#performance).

## 1. Sıra: önce ölç

```
tahmin yaz → ölç → profil → TEK şeyi değiştir → aynı ölçümü tekrarla
```

İki düzeltmeyi birlikte yapsaydık havuzun throughput'a etkisiz olduğunu hiç
öğrenemezdik.

## 2. Ölçüm betiği: `bench.py`

Her ölçüm: `down -v` → migrate → ısınma (30 run) → saat damgası → k6 → bütün
run'lar bitene kadar bekle → **süreleri Postgres'ten** hesapla
(`updated_at - created_at`, `percentile_cont`).

Neden k6'nın süresi değil? k6 durumu 250 ms'de bir soruyor; ölçüm o kadar
bulanık olurdu.

## 3. Slot = tam bir `Worker`

```python
workers = [Worker(connect(), connect(), llm, tools, SystemClock(),
                  f"{worker_id}-{slot}") for slot in range(slots)]
await serve_all(workers, redis, stop.is_set)     # asyncio.TaskGroup
```

`Worker` sınıfında tek satır değişmedi. Doğruluk zaten "birden çok worker aynı
kuyruğu tüketir" varsayımına dayanıyordu; slotlar da öyle.

| Paylaşılan | Ayrı |
|---|---|
| LLM istemcisi (rate limit tek), tool registry, Redis istemcisi | İki Postgres bağlantısı, consumer adı, lease sahibi |

Bağlantılar neden ayrı? Bir psycopg bağlantısı aynı anda tek komut çalıştırır
ve transaction bağlantıya aittir ([Bölüm 10](10_worker.md)).

`to_thread` havuzu da büyütülür (`2 × slot + 4`): yoksa slotlar thread sırası
beklerdi.

**Alternatifler:** (a) daha çok process: çalışır, ama her biri bellekte bir
Python; (b) async psycopg + ortak havuz: bütün store fonksiyonları değişir.

**Bedeli:** çökme artık 8 run'ı birden keser; bir tool event loop'u bloklarsa
8 heartbeat birden gecikir.

## 4. API havuzu: `routes.connection()`

```python
_pool = ConnectionPool(url, min_size=1, max_size=10,
                       kwargs={"autocommit": True},
                       check=ConnectionPool.check_connection, timeout=5)
```

- `autocommit=True`: transaction'ları kod açıkça açıyor, `create_run` aynı kaldı.
- `check=`: Postgres yeniden başlarsa ölü bağlantı kullanıcıya verilmez.
  Bedeli her alışta bir gidiş-dönüş.
- Veritabanı yoksa istek artık hemen değil, 5 sn sonra 500 döner.

## 5. Sonuçları okumak

| Gördüğün | Anlamı |
|---|---|
| Process ekledikçe doğrusal artış, DB boş | Sınır worker'ın kendisinde |
| Slot ekledikçe düşüş | Process doydu; slotlar birbirine ayak bağı |
| CPU düştü, throughput aynı | İyileştirdiğin şey darboğaz değildi |
| 10 kullanıcıda 2 ve 4 process aynı sonuç | Yük üreteci sınırlıyor (Little) |

## Kendin yaz

1. `percentile_cont` ile p95 sorgusunu bakmadan yaz.
2. `serve_all`'u yaz. `TaskGroup` yerine `gather` kullansan, bir slot hata
   verince diğerleri ne olurdu?
3. `test_slots_of_one_process_work_side_by_side` testinde bütün slotlara aynı
   bağlantıyı vermeyi dene (testin içinde). Ne olur, neden?
4. `bench.py matrix --concurrency 1,2,4,8 --vus 50 --runs 200 --reps 1 --out
   denemem` koş; eğriyi çiz ve tepe noktasını tahmininle karşılaştır.

## Sorular

1. Havuz API CPU'sunu yarıdan fazla düşürdü, throughput neden artmadı?
2. 1 slotlu worker 2,5 run/s yapıyor. Gerçek model çağrısı 2 sn sürseydi 8 slot
   yeterli olur muydu?
3. Neden slot sayısını 64 yapmıyoruz?
4. Kapalı yük modeli hangi durumda sistemi olduğundan iyi gösterir?
5. `max_connections=100` olan bir Postgres'e kaç varsayılan worker sığar?

<details><summary>Cevaplar</summary>

1. Darboğaz API değil worker process'iydi. Dar olmayan yeri genişletmek akışı
   artırmaz.
2. Büyük olasılıkla hayır. Run 4 × 2 sn bekler ama CPU'su aynı kalır; process
   doymadan çok daha fazla run taşıyabilir. Ölçmeden sayı söylenmez.
3. Ölçüm: 8'den sonra throughput düşüyor (64'te 8,4), ve her slot 2 bağlantı.
4. Sistem yavaşlayınca kullanıcılar yeni istek göndermez; en kötü anlarda az
   örnek alınır (coordinated omission).
5. API 10 + publisher 1 + CLI payı düşünce, 16'lık worker'lardan yaklaşık 5.

</details>
