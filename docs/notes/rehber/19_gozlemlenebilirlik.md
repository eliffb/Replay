# Rehber 19: Gözlemlenebilirlik

`obs/`, `store/health.py`, `observability/`.
Kavramlar: [week8_kavramlar.md](../week8_kavramlar.md).

## 1. Kurulum: `obs/setup.py`

```python
if _enabled or not env("OTEL_EXPORTER_OTLP_ENDPOINT", ""):
    return _enabled
```

Endpoint yoksa SDK kurulmaz; kodun geri kalanı API'yi çağırmaya devam eder ama
hiçbir şey olmaz. Bu yüzden `if telemetry:` diye dallanan tek satır yok.

`service.instance.id = makine-pid`: iki worker'ın sayaçları aynı seriye
yazılırsa değer bir yukarı bir aşağı oynardı.

## 2. Trace'i process'ler arasında bağlamak

```
create_run:  with span("run.create"):  runs.traceparent = current_traceparent()
work_on:     with span("run.work", ..., traceparent=runs.traceparent)
```

Sonra bir kopya mesajla da yola çıkar:

```
enqueue_run:    outbox.payload = {run_id, traceparent}      -- runs'tan kopya
publish_batch:  tracing.publishing → "outbox.publish" span'i, mesaja onun id'si
worker:         join(runs.traceparent, mesajdaki) → run.work'ün üstü
```

- `outbox.publish` mesajın **zamanı geldiği** andan gönderildiği ana kadar
  sürer. Planlı bir retry'ın beklemesi gecikme sayılmaz.
- `join`: mesajdaki bağlam başka bir trace'i gösteriyorsa yok sayılır. Mesaj
  ipucudur, karar Postgres'tedir (lease'te olduğu gibi).
- Neden yalnız mesajda değil? `--once` mesaj okumaz.
- Redis kapalıyken her deneme hatalı bir `outbox.publish` span'i üretir.

Telemetri kapalı bir CLI ile yaratılan run'da sütun boştur; `trace_context`
ilk claim'de bir kök açıp `coalesce` ile yazar (iki worker yarışsa da tek trace).

## 3. Devralmayı tanımak

Önceden "süresi dolmuş lease" iki şeyi birden anlatıyordu: işini bitirip
bırakan da (`release` süreyi `now` yapar), ölen de. Yeni sütun:

```sql
released = false,
taken_over_from = CASE WHEN leases.released THEN NULL ELSE leases.worker_id END
```

`release` → `released = true`. Tek SQL ifadesi içinde eski satırı okuyup yeni
değeri yazdığı için araya kimse giremez.

`lease.takeover` span'i **hemen biter**: devralan worker da ölse gönderilmiş
olma ihtimali yüksek.

## 4. Adım span'i: `StepTrace`

Döngü adımı bir fonksiyon değil, birkaç turdan oluşuyor; `with` bloğu uymaz.

- `StepStarted` yazılınca açılır, `StepCompleted` yazılınca kapanır.
- `drive` yarım bir adımla başlarsa `resumed=True` ile açılır.
- `drive` çıkarken (retry, onay, durdurma, hata) `finally` kapatır ve nedenini
  yazar.

Yani bir adım iki worker'a bölünürse iki span olur. Bu doğru: her biri kendi
yaptığı kısmı ölçer. Onay beklerken geçen gün adım süresine **girmez**; run
süresine girer.

## 5. LLM ve tool span'leri

`llm_call` ve `tool_call` birer context manager: span açar, süreyi histograma
yazar, hata olursa **yalnız tipini** işaretler.

```python
record_exception=False,
set_status_on_exception=False,
```

OpenTelemetry'nin varsayılanı exception mesajını ve stack trace'i span'e
yazar. Kapattık: mesajda argüman ya da sır olabilir.

## 6. Metrikler: `obs/metrics.py`

| Nerede artıyor? | Neden orada? |
|---|---|
| `record_event` (commit'ten **sonra**) → `observe_event` | Her event tek kapıdan geçiyor; geri alınan yazma sayılmaz |
| `llm_call` | Para, cevap kaydedilsin edilmesin harcandı |
| `work_on` | Devralma ve kaybedilen lease event değil |
| Publisher | Outbox/DLQ bir olay değil, bir **durum** |

Tuzaklar:

- `decided_by` bir insan adı olabilir → `policy` / `timeout` / `human`.
- Model adı run'ı yaratan kişiden gelir → en fazla 20, sonrası `other`.
- Tool adını model seçer; ama kayıtlı olmayan ad politikada reddedildiği için
  etikete ulaşamaz.
- Histogramın varsayılan kovaları milisaniye içindir; saniye için kendi
  kovalarımızı verdik.
- Sayaç CLI gibi kısa ömürlü bir process'te artarsa değeri sabit 1 olan seriler
  oluşur ve `increase()` hep 0 görür. Bu yüzden "başlayan run" worker'da sayılır.
- `start_from_zero`: sayaç 0 olarak önceden görünsün ki ilk artış kaybolmasın.

## 7. Dashboard ve alarmlar

`observability/grafana/dashboards/replay.json` dosyadan yüklenir (elle
tıklayarak değil), yani git'te durur. Üç satır: RED, maliyet, kuyruk/kurtarma.
Alarm kuralları `observability/alerts.yaml`.

## Kendin yaz

1. `span` context manager'ını bakmadan yaz. `record_exception=False` satırını
   sil, `test_no_content_reaches_spans_or_metrics` ne diyor? Geri al.
2. `release` içinden `released = true`'yu sil. Hangi test kırılır? Geri al.
3. Yeni bir metrik ekle: tool çıktısının kaç kez kesildiği. Hangi tür? Hangi
   etiket?
4. Grafana'da "tool'a göre hata oranı" paneli için sorguyu yaz.

## Sorular

1. Telemetri kapalıyken `tracing.current_traceparent()` ne döner, neden önemli?
2. Çöken worker'ın harcadığı token'lar maliyet panelinde görünür mü?
3. Adım p95'i düşük ama run p95'i saatlerce: nereye bakarsın?
4. Gauge'ları neden publisher ölçüyor, her worker değil?

<details><summary>Cevaplar</summary>

1. `None`; sütun boş kalır, hiçbir sahte bağlam saklanmaz.
2. Gönderilmişse evet, son gönderimden sonrakiler hayır. Doğru sayı için
   `LlmResponded` event'leri okunur.
3. İş değil bekleme: retry'lar, onay bekleyen run'lar, kuyruk gecikmesi.
4. Aynı sayıyı N worker ölçerse N kopya olur; sistem durumu tek yerden ölçülür.

</details>
