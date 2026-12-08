# Hafta 10 Mimarisi: Ölç, bul, düzelt, tekrar ölç

## Düzenek (`loadtests/`)
```
k6 ──POST /runs──> api ──> postgres <── publisher ──> redis <── worker ──> mock-llm
 └──GET /runs/{id} (250 ms'de bir)
bench.py: temiz kurulum → ısınma → k6 → Postgres'ten süreler → CSV
```
Ayrı bir Compose projesi (`replay-bench`): kendi veritabanı var, geliştirme
verisine dokunmaz. Her şey Docker ağı içinde.

| Dosya | İş |
|---|---|
| `compose.yaml` | Tek kullanımlık yığın |
| `load.js` | k6: kapalı ve açık model |
| `bench.py` | Matrisi koşar, CSV ve profil yazar |
| `plot.py` | Grafikler |
| `results/` | Ham sonuçlar ve profiller |

## Hikâye
1. **Önce:** 2,5 run/s (1 worker). Process ekledikçe doğrusal artış; Postgres
   toplam sorgu süresi 60 sn'de ~1 sn. Worker bekliyor.
2. **Slotlar:** tek process 8 run'ı birlikte yürütüyor → 10,0 run/s. Daha fazla
   slot kötüleştiriyor. API CPU %314, HTTP p95 1 sn.
3. **API havuzu:** HTTP p95 288 ms, API CPU %123, Postgres %41. Ama run/s
   neredeyse aynı (10,8): sınır API değilmiş.
4. **Kalan sınır:** process başına CPU. 8 slotlu 1/2/4 process → 11/19/36 run/s.

## Tahminim ve gerçek
| Tahmin | Gerçek |
|---|---|
| Worker tek run işliyor, tavan o | Doğru: en büyük kazanç |
| API her istekte bağlantı açıyor | İsraf doğru, ama throughput'u sınırlamıyordu |
| Publisher'ın 200 ms yoklaması | Ayrıca ölçülmedi; run başına bir kez, ~0,5 sn'lik run'da görünür bir pay olabilir |

## Sıradaki adım (yapılmadı)
Her event ayrı bir transaction ve 6-8 gidiş-dönüş. `SELECT ... FOR UPDATE` +
`INSERT` + `UPDATE` tek ifadeye indirilebilir ya da psycopg pipeline modu
denenebilir. Fencing (I3) ve boşluksuz `seq` bu kodda: önce kazanç ölçülmeli.

Cevaplayamadığım bir şey: 1000 run'lık koşular 300 run'lıklardan daha düşük
throughput veriyor (10,8 ve 13,0). Nedenini araştırmadım.

## Kendin dene
```powershell
docker build -t replay-bench:current .
uv run python loadtests/bench.py matrix --workers 1 --vus 20 --runs 100 --reps 1 --out denemem
uv run python loadtests/bench.py matrix --workers 1 --vus 20 --runs 100 --reps 1 --concurrency 8 --out denemem
uv run python loadtests/bench.py open --workers 1 --rate 5 --reps 1 --profile --out denemem
uv run python loadtests/bench.py down
```
`--out denemem` olmadan sonuçlar `matrix.csv` dosyasına **eklenir** ve kayıtlı
ölçümlere karışır.
