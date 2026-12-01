# Hafta 3 notları: kavramlar

Kodun anlatımı: [week3_mimari.md](week3_mimari.md).

## Event sourcing

Durumu doğrudan saklamak yerine **olanları sırayla** saklayıp durumu onlardan
hesaplamak. Banka hesabı gibi: bakiye, hareketlerin toplamıdır.

| Terim | Anlamı |
|---|---|
| **Event** | Olmuş bitmiş bir olgu. Geçmiş zamanla adlandırılır (`StepStarted`) |
| **Event log** | Bir run'ın sıralı, değişmez event listesi |
| **Fold (reduce)** | Event'leri tek tek uygulayıp son durumu üretme |
| **Projection** | Event'lerden türetilen tablo (`runs.status`, `steps`) |
| **Snapshot** | Belirli bir seq'teki durumun kaydı; baştan hesaplamayı kısaltır |
| **Hibrit model** | Event log ve güncel durum tabloları birlikte |

Fold'un özü:

```
durum = boş
her event için:  durum = apply(durum, event)
```

## Saf fonksiyon

Aynı girdiye hep aynı çıktıyı verir ve dışarıya dokunmaz: veritabanı, saat,
rastgelelik yok; girdisini de değiştirmez. `apply` saf olmasaydı aynı geçmiş
farklı durumlar üretebilirdi ve replay anlamsız olurdu.

**Immutability:** `RunState` `frozen`; değişiklik `model_copy` ile **yeni
nesne** üretir. Listeler yerine `tuple` kullanılır.

## Dayanıklı yürütme (durable execution)

Process ölse de işin kaldığı yerden sürmesi.

- **Write-ahead:** Önce niyeti veya sonucu kaydet, sonra ilerle.
- **Resume:** Event'leri fold et, durumdan sıradaki adımı bul.
- **Tehlikeli boşluk:** "İstedim" yazıldı, "oldu" yazılmadı. Gerçekte ne
  olduğunu bilemezsin.
- **kill -9:** Process'e temizlik şansı vermeden öldürme. `finally` bile
  çalışmaz.
- **Graceful shutdown:** `SIGTERM` / `Ctrl+C` gelince elindeki işi bitirip
  çıkma. Yarım kalan run `running` kalır ve sonra devam eder.

İkisi ayrı: graceful shutdown **kibar** durumdur; dayanıklılık `kill -9`'a
göre tasarlanır.

## Postgres kilitleri

| Terim | Anlamı |
|---|---|
| `FOR UPDATE` | Satırı transaction bitene kadar kilitle; diğerleri **bekler** |
| `SKIP LOCKED` | Kilitli satırı beklemeden **atla**; kuyruk için ideal |
| **Advisory lock** | Satıra değil, senin seçtiğin bir sayıya konan kilit. Bağlantı kapanınca kendiliğinden bırakılır |

`SKIP LOCKED` yalnızca **claim anındaki** çakışmayı önler. Transaction bitince
kilit de gider; uzun süren işin sahipliğini korumaz. Hafta 4'te bunun için
**lease** gelecek.

## Test teknikleri

- **Property-based test (hypothesis):** Örneği sen yazmazsın, kuralı yazarsın
  ("iki parçada fold = tek seferde fold"). Kütüphane yüzlerce örnek üretir ve
  hata bulursa en küçüğüne indirger.
- **Fault injection:** Hatayı bilerek, belirli noktada çıkarma.
  `REPLAY_CRASH_AT=before:ToolResulted` tool çalıştıktan sonra, kayıttan önce
  process'i öldürür.
- Rastgele öldürmeye göre belirli noktada öldürme her pencereyi **kesin** dener.

## Mülakat soruları

1. Fold neden saf olmalı?
2. Snapshot silinirse veri kaybolur mu?
3. `runs.status` ile event'ler çelişirse hangisi doğru? Neden çelişemezler?
4. `SKIP LOCKED` ile `FOR UPDATE` farkı ne?
5. `LlmRequested` var, `LlmResponded` yok: ne yapıyorsun, bedeli ne?
6. Aynı boşluk bir ödeme tool'unda olsaydı?
7. Tek worker varsayımı kalkarsa `running` run'ları devralmak neden tehlikeli?
