# Rehber 02: Veritabanı ve event log

## 1. Tablolar (6 migration)

Aşağıdaki şema ilk dört migration'ı anlatıyor. `0005` `tool_executions` ve
`dead_letters` ([Bölüm 16](16_idempotency_retry_dlq.md)), `0006` `approvals`
([Bölüm 17](17_izin_onay.md)) ekliyor.

```
runs ─────────┬──< events      (run_id, seq)     yalnız ekleme, gerçeğin kaynağı
 id (uuid)    ├──< steps       (run_id, step_no) türetilmiş, hızlı sorgu için
 status       ├──< snapshots   (run_id, upto_seq) önbellek
 last_seq     ├──  leases      (run_id)          kim yazabilir, ne zamana kadar
 agent_def    └──  outbox      (payload->>'run_id') Redis'e gidecek mesajlar
 input
```

### `0001_init.sql`

| Tablo | Önemli sütunlar | Neden? |
|---|---|---|
| `runs` | `status`, `last_seq`, `agent_def jsonb`, `input jsonb` | Run'ın **şu anki** durumu; `last_seq` sıradaki seq'i üretmek için sayaç |
| `steps` | `PRIMARY KEY (run_id, step_no)`, `status`, `attempts` | "Hangi adım ne durumda" listesi; event'leri fold etmeden |
| `events` | `PRIMARY KEY (run_id, seq)`, `type`, `schema_version`, `payload jsonb` | Olan her şey, sırayla |

`events.schema_version`: Event'in yapısı ileride değişirse eski kayıtları
okuyabilmek için. Şu an hep 1.

`jsonb` neden? Her event tipinin alanları farklı. Her tip için ayrı tablo
yerine tek tabloda esnek veri. Doğrulamayı pydantic yapıyor.

### `0002_events_append_only.sql`

```sql
CREATE TRIGGER events_no_update_delete
BEFORE UPDATE OR DELETE ON events
FOR EACH ROW EXECUTE FUNCTION prevent_event_mutation();  -- RAISE EXCEPTION
```

Uygulama kodunda bir hata olsa bile veritabanı event'in değişmesine izin
vermez. **Kuralı en alt katmana koymak**: kod yanılsa da veri korunur.

### `0003_snapshots.sql`

`snapshots(run_id, upto_seq, state_version, state jsonb)`. "seq 10'a kadar
fold edilmiş durum budur." Bölüm 08'de.

### `0004_outbox_and_leases.sql`

`outbox` ve `leases`. Bölüm 09 ve 11'de. İki **kısmi index** dikkat çekici:

```sql
CREATE INDEX outbox_unpublished ON outbox (id) WHERE published_at IS NULL;
```

Yalnızca gönderilmemiş satırları içerir. Outbox milyonlarca satır olsa da bu
index küçük kalır, publisher'ın sorgusu hızlıdır.

## 2. Migration aracı: `migrate.py`

Kendi yazdığımız basit araç (Alembic gibi kütüphane yerine):

```python
CREATE TABLE IF NOT EXISTS schema_migrations (filename text PRIMARY KEY)

for path in sorted(directory.glob("*.sql")):       # 0001, 0002, ... sırayla
    with conn.transaction():                        # her dosya kendi transaction'ında
        zaten uygulandıysa: atla
        dosyayı çalıştır
        schema_migrations'a dosya adını ekle       # aynı transaction'da!
```

**Kilit nokta:** SQL dosyası ile "uygulandı" kaydı **aynı transaction'da**.
Ya ikisi birden olur ya hiçbiri. Yarım kalmış migration olmaz (Postgres'te
DDL de transaction içinde geri alınabilir; MySQL'de bu böyle değil).

`MigrationError`: Tablo zaten varsa (`DuplicateTable`) kullanıcıya ne
yapacağını söyleyen mesaj üretir.

## 3. Event eklemek: `store/events.py` → `append_event`

Projenin kalbindeki 30 satır:

```python
def append_event(conn, run_id, event, now) -> int:
    SELECT last_seq FROM runs WHERE id = %s FOR UPDATE   # 1. satırı kilitle
    yoksa → RunNotFoundError
    seq = last_seq + 1                                   # 2. yeni numara
    INSERT INTO events (run_id, seq, type, schema_version, payload, created_at)
    UPDATE runs SET last_seq = seq, updated_at = now     # 3. sayacı ilerlet
    return seq
```

### Neden `FOR UPDATE`?

İki worker aynı anda aynı run'a yazarsa ikisi de `last_seq = 5` okur, ikisi
de 6 yazmaya çalışır. `FOR UPDATE` satırı kilitler: ikincisi birincinin
transaction'ı bitene kadar **bekler**, sonra 6'yı görür ve 7 yazar.

### Neden `MAX(seq) + 1` değil? (ADR-001)

Deney yapıldı (`experiments/seq_benchmark.py`), aynı run'a 50 eşzamanlı yazar:

| Yöntem | Süre |
|---|---:|
| `MAX(seq)+1`, çakışınca yeniden dene | 7,36 sn |
| Sayaç + `FOR UPDATE` | 0,43 sn |

`MAX` yönteminde iki yazar aynı seq'i bulur, biri primary key hatası alır ve
baştan dener. Kilit ise sıraya sokar, kimse boşuna çalışmaz.

**Bedeli:** Aynı run'a yazmalar sıraya girer. Farklı run'lar birbirini
beklemez (kilit satır bazında).

### Transaction'ı kim açar?

`append_event` **kendi transaction'ını açmaz**, çağıranınkinin içinde çalışır.
Böylece `create_run` ve `record_event` event'i diğer yazmalarla (runs,
outbox, steps, snapshot) **tek transaction**'da birleştirebilir. Bu kalıbı
çok göreceksin: alt seviye fonksiyon "transaction içinde çağrıl" der, üst
seviye fonksiyon `with conn.transaction():` açar.

## psycopg 3'ten bilmen gerekenler

| Kod | Anlamı |
|---|---|
| `psycopg.connect(url, autocommit=True)` | Her komut kendi başına commit olur; transaction'ı biz `conn.transaction()` ile açarız |
| `with conn.transaction():` | Blok başarıyla biterse COMMIT, istisna olursa ROLLBACK. İç içe kullanılırsa SAVEPOINT olur |
| `%s` | Parametre; SQL injection'a karşı **asla** f-string ile değer koyma |
| `Jsonb(dict)` | Python dict'ini jsonb olarak gönder |
| `class_row(RunRow)` | Satırı dataclass'a çevir |
| `psycopg.errors.ForeignKeyViolation` | Postgres hata kodlarının Python sınıfları |

Worker kodu `autocommit=True` kullanır. Neden? Varsayılan modda psycopg ilk
sorguda gizlice bir transaction açar ve sen commit edene kadar açık kalır.
Uzun süre açık kalan transaction kilitleri tutar ve MVCC çöpü biriktirir
(Brandur'un yazısı, `week4_okumalar.md`).

## Kendin yaz

1. `events` tablosunun `CREATE TABLE`'ını ezberden yaz.
2. `append_event`'i bakmadan yaz. Sonra kontrol et: `FOR UPDATE` var mı?
   `RunNotFoundError` var mı? `updated_at` güncelleniyor mu?
3. Düşünce deneyi: `FOR UPDATE`'i silersen hangi test kırılır?
   (`tests/integration/test_event_log.py` içinde eşzamanlı yazma testine bak.)

## Sorular

1. Trigger olmasaydı event log'u kim koruyacaktı? Neden yetmezdi?
2. `append_event` neden `conn.transaction()` açmıyor?
3. `runs.last_seq` ile `events` tablosundaki en büyük seq ne zaman farklı
   olabilir?
4. Migration dosyasını ve `schema_migrations` kaydını ayrı transaction'larda
   yapsaydık hangi kötü durum oluşurdu?

<details><summary>Cevaplar</summary>

1. Yalnız uygulama kodu. Elle bağlanıp `DELETE` yazan biri veya kodda bir
   hata bunu aşabilirdi. Trigger veritabanı seviyesinde, herkes için geçerli.
2. Çağıranın transaction'ının parçası olsun diye: event, runs/steps/outbox
   güncellemeleriyle ya birlikte yazılır ya hiç yazılmaz.
3. Hiçbir zaman, ikisi aynı transaction'da güncelleniyor. Farklı olsaydı bu
   bir hata olurdu.
4. SQL çalışıp kayıt yazılamadan çökerse: bir sonraki çalıştırma dosyayı
   tekrar uygulamaya çalışır ve "tablo zaten var" hatası alır. Tersi de
   olabilirdi: kayıt yazıldı ama tablo yok.

</details>
