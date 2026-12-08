# Hafta 10 Kavramları: Yük testi ve darboğaz

## Ne ölçüyoruz?
- **Throughput:** saniyede biten run.
- **Latency:** run'ın oluşturulmasından bitmesine geçen süre.
- **Percentile:** p95 = run'ların %95'i bundan hızlı. Ortalama, yavaş azınlığı
  saklar.

## Kapalı ve açık yük modeli
- **Kapalı:** N kullanıcı; her biri işi bitmeden yenisini başlatmaz. Sistem
  yavaşlarsa yük de yavaşlar.
- **Açık:** saniyede R yeni run, sistem yetişse de yetişmese de.

**Coordinated omission** (Gil Tene): kapalı modelde yavaş bir an yaşanınca yük
üreteci beklediği için o sırada gelmesi gereken istekler hiç ölçülmez; sonuç
olduğundan iyi görünür.

Bizde: 5 run/s açık yükte eski worker'ın p95'i 29 sn, yenisinin 0,7 sn.

## Little yasası
`aynı anda işte olan = throughput × latency`

İki işe yarar sonucu:
- 1 worker 2,6 run/s ve 10 run aynı anda → latency ≈ 3,8 sn (ölçülen 3,65).
- 10 kullanıcıyla, run'lar 0,5 sn sürüyorsa en fazla ~15-20 run/s üretilebilir.
  Orada ölçtüğün sistemin kapasitesi değil, **yük üretecinin sınırıdır**.

## Darboğaz
Sistemin hızını belirleyen tek en dar yer. Onu açınca başka bir yer darboğaz
olur. Başka yeri hızlandırmak throughput'u değiştirmez (havuz örneği: API CPU
%314'ten %123'e indi, run/s 10,0'dan 10,8'e çıktı).

## Doygunluk
Gelen iş kapasiteyi aşınca kuyruk büyür ve latency sınırsız artar. Throughput
düz kalır; kötüleşen bekleme süresidir.

## Güvenilir ölçüm
- Her ölçüm boş veritabanıyla başlar, önce ısınma koşusu yapılır.
- En az 3 tekrar, medyan alınır (bir koşuda 10,06 yerine 8,0 gördük).
- Ortam yazılır: CPU, RAM, sürümler, mock gecikmesi.
- Yük üretecinin CPU'su da kaydedilir.
- Yükün **gerçekten geldiği** doğrulanır (aşağıdaki hata).

## Profil araçları
| Araç | Neyi söyler? |
|---|---|
| `pg_stat_statements` | Hangi sorgu toplamda ne kadar sürdü, kaç kez çağrıldı |
| Redis `INFO commandstats`, `SLOWLOG` | Komut süreleri |
| `py-spy` | Python process'i zamanını hangi satırda geçiriyor |
| `docker stats` | Hangi konteyner CPU yakıyor |

**Yaşadığımız hata:** ilk `py-spy` ölçümünde k6 hiç çalışmamıştı (Git Bash yolu
değiştirmiş, çıktı susturulmuştu). Boştaki worker "bekliyor" göründü ve bu,
beklenen sonuca benzediği için fark edilmedi. Ders: ölçümle birlikte "kaç run
bitti?" sorusunu da kaydet.

## Eşzamanlılık: process, thread, asyncio
Worker I/O bekliyor (model, tool, veritabanı), o yüzden tek process birçok
run'ı aynı anda taşıyabilir. Ama Python kodu GIL yüzünden aynı anda tek
çekirdekte çalışır: bir noktadan sonra yeni slot yerine yeni process gerekir.

## Bağlantı havuzu
Her yeni Postgres bağlantısı = yeni bir sunucu process'i + parola doğrulaması
(SCRAM bilerek pahalıdır). Havuz bağlantıyı açık tutup yeniden kullanır.
