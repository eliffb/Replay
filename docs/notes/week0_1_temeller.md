# Hafta 0-1 notları: temeller

## Büyük resim

Replay, bir AI agent'ın çalışmasını **kaydeden** ve çökse bile **kaldığı yerden
sürdürebilen** bir motor. Bunun için iki soruya her an cevap verebilmeli:
"Run şu an hangi durumda?" ve "Buraya nasıl geldi?"

| Tablo | Cevapladığı soru | Değişir mi? |
|---|---|---|
| `runs` | Şu an ne durumda? | Güncellenir |
| `events` | Ne oldu, hangi sırayla? | Yalnızca ekleme |

İkisini birlikte tutmaya **hibrit model** denir.

## Hafta 0 terimleri

| Terim | Anlamı | Projede |
|---|---|---|
| **uv** | Python paket ve ortam yöneticisi | `pyproject.toml`, `uv.lock` |
| **Lock dosyası** | Her paketin kesin sürümü; her makinede aynı kurulum | `uv.lock` |
| **dev bağımlılığı** | Yalnızca geliştirirken gereken paket (pytest, ruff) | `--no-dev` ile imaja girmez |
| **Linter (ruff)** | Kodu çalıştırmadan hata ve stil kontrolü | CI |
| **Tip kontrolü (mypy)** | Tip uyuşmazlığını çalıştırmadan bulur | CI |
| **CI** | Her push'ta otomatik lint, tip, test, build | `.github/workflows/ci.yml` |
| **Container / imaj** | İmaj paketlenmiş uygulama, container onun çalışan hâli | `Dockerfile` |
| **Compose profili** | Servislerin yalnızca istenen grubunu açma | `core`, `queue`, `ai` |
| **testcontainers** | Test için geçici, gerçek bir Postgres açar | `tests/integration` |
| **Structured logging** | Logu makinenin okuyacağı JSON olarak yazma | `logging.py` |

**Yaşanmış ders:** `psycopg` dev bağımlılığındaydı. CI yeşildi, çünkü
`docker build` uygulamayı hiç çalıştırmaz. "Build geçti" ile "uygulama açılıyor"
aynı şey değil.

### Clock ve IdGen (dependency injection)

Kod doğrudan `datetime.now()` ve `uuid4()` çağırmaz, `Clock` ve `IdGen`
arayüzlerini kullanır. Testte sahtesi verilir.

- **Neden test:** "30 saniyelik süre doldu" senaryosunu beklemeden,
  `FakeClock.advance()` ile denersin.
- **Neden replay:** Zaman ve rastgele id her seferinde değişir. Kaydedip geri
  vermek için tek bir kapıdan geçmeleri gerekir.
- **Protocol:** Python'un "şu metotlara sahip her şey olur" arayüzü; miras gerekmez.

### asyncio

- **Event loop:** Tek iş parçacığında çok sayıda bekleyen işi sırayla yürütür.
- **Coroutine / await:** `await`, "bunu beklerken başkaları çalışsın" demek.
- **Bloklayan kod:** `time.sleep` veya senkron dosya okuma tüm loop'u durdurur.
  Çare `asyncio.to_thread`.
- **Cancellation / timeout:** `asyncio.timeout` süre dolunca işi iptal eder.

## Hafta 1 terimleri

### Transaction

Ya hepsi olur ya hiçbiri. `POST /runs` run satırını ve `RunCreated` event'ini
aynı transaction'da yazar; "run var ama event'i yok" durumu oluşamaz.

### Yarış durumu ve satır kilidi

İki yazıcı aynı anda `last_seq = 5` okursa ikisi de 6 yazmaya çalışır.

- **İyimser yol:** `MAX(seq)+1` dene, çakışırsa tekrar dene.
- **Kötümser yol (seçilen):** `SELECT ... FOR UPDATE` satırı kilitler, diğerleri
  sırada bekler. Ölçüm: 7.4 s yerine 0.43 s (ADR-001).
- **Bedeli:** Aynı run'a yazmalar sıraya girer. Farklı run'lar etkilenmez.

Bu mantık `store/events.py` içindeki `append_event()` fonksiyonunda.
Transaction'ı **çağıran** yönetir, böylece event başka değişikliklerle birlikte
atomik yazılabilir.

### Isolation level

Eşzamanlı transaction'ların birbirini ne kadar gördüğü. Postgres varsayılanı
**Read Committed**: her sorgu o ana kadar commit edilmiş veriyi görür. Burada
doğruluğu isolation seviyesi değil, **satır kilidi** sağlıyor.

### Append-only ve trigger

`events` satırları değiştirilemez. Bu kural koda değil veritabanına konuldu:
bir **trigger**, `UPDATE` ve `DELETE` geldiğinde hata fırlatır. Kodda hata olsa
bile geçmiş bozulmaz. (Sınır: `TRUNCATE` ve yetkili kullanıcı bunu aşabilir.)

### Durum makinesi

`pending → running → succeeded | failed | dead`, arada `waiting_approval`.
`transition()` saf bir fonksiyon: yan etkisi yok, geçersiz geçişte hata verir.

### Migration

Şema değişikliklerinin sıralı SQL dosyaları. `migrate.py` uygulananları
`schema_migrations` tablosuna yazar ve ikinci kez çalıştırmaz.

### Diğer

- **Birincil anahtar `(run_id, seq)`:** Aynı seq iki kez yazılamaz; ayrıca
  "bu run'ın event'leri sırayla" sorgusu için hazır index.
- **jsonb:** Postgres'in sorgulanabilir JSON tipi.
- **schema_version:** Event biçimi ileride değişirse eski kayıtlar okunabilsin.
- **ADR:** Bir kararı, seçenekleri ve bedeliyle yazan kısa belge.

## Mülakat soruları

1. `MAX(seq)+1` neden yarış durumu yaratır?
2. `FOR UPDATE` neyi, ne zamana kadar kilitler?
3. Append-only kuralını neden veritabanında zorladın?
4. `runs` event'lerden türetilebiliyorsa neden ayrıca tutuluyor?
5. `Clock` arayüzü olmasaydı hangi test zorlaşırdı?
