# Hafta 8: Mimari (trace, metrik, Grafana)

Ayrıntı: [Rehber 19](rehber/19_gozlemlenebilirlik.md). Karar:
[ADR-008](../adr/008-observability.md).

```
cli / api ─┐
worker  ───┼── OTLP :4318 ──> collector ──> Tempo (trace) ─┐
publisher ─┘                      └──────── Prometheus ────┴─> Grafana :3000
```

## Değişen dosyalar

| Dosya | Ne yapar? |
|---|---|
| `obs/setup.py` **yeni** | Endpoint varsa SDK'yı kurar |
| `obs/tracing.py` **yeni** | Span yardımcıları, `StepTrace` |
| `obs/metrics.py` **yeni** | Tüm metrikler, etiket kuralları, maliyet |
| `store/health.py` **yeni** | Outbox, DLQ, onay, bekleyen run sayıları |
| `migrations/0007_observability.sql` **yeni** | `runs.traceparent`, `leases.released`, `taken_over_from` |
| `store/runs.py` | Trace'i saklar; commit sonrası event'i sayar |
| `store/leases.py` | Devralmayı ayırt eder |
| `worker/runner.py` | `run.work`, `lease.takeover` |
| `worker/agent_loop.py` | Adım, LLM ve tool span'leri |
| `queue/publisher.py` | 5 saniyede bir sistem durumunu ölçer |
| `store/outbox.py`, `queue/streams.py` | `traceparent`'ı mesajla taşır, `outbox.publish` yazar |
| `logging.py` | Log satırına `trace_id` |
| `observability/`, `compose.yaml` | `obs` profili, dashboard, alarm kuralları |

## Trace bağlamı nereden taşınıyor?

```
runs.traceparent ──kopya──> outbox satırı ──publisher──> Redis mesajı ──> worker
 (asıl kaynak)               "outbox.publish" span'i                     "run.work"
```

`outbox.publish` span'inin uzunluğu, mesajın outbox'ta beklediği süredir.
Redis'te beklediği süre, o span ile `run.work` arasındaki boşluktur. `--once`
mesaj okumaz; orada `run.work` doğrudan `run.create`'e bağlanır.

## Ölçüm

Boştaki `obs` yığını bu makinede yaklaşık 180 MB (collector 46, Tempo 55,
Grafana 58, Prometheus 21). Yük altında artar; `docker stats` ile bak.

## Kendin dene

Her terminalde önce (ya da `.env`'e yaz):

```powershell
$env:OTEL_EXPORTER_OTLP_ENDPOINT = "http://localhost:4318"
$env:OTEL_METRIC_EXPORT_INTERVAL = "5000"
$env:REPLAY_PRICES = "examples/prices.yaml"
```

```powershell
docker compose --profile core --profile queue --profile ai --profile obs up -d --build
uv run replay db migrate          # 0007

# T1
uv run replay publisher
# T2
uv run replay worker
# T3
1..10 | ForEach-Object { uv run replay runs create "merhaba" --tool echo }
```

Grafana: http://localhost:3000 → Dashboards → Replay → **Replay**.
Rakamlar için `--once` değil sürekli çalışan worker kullan.

**Çökme ve devralma (ekran görüntüsü al):**

```powershell
# T2: worker'ı durdur, sonra
$env:REPLAY_CRASH_AT = "after:LlmResponded"
uv run replay worker
# T3
$id = uv run replay runs create "cokme" --tool echo   # T2 ölür
# T2
Remove-Item Env:REPLAY_CRASH_AT
uv run replay worker                                   # ~1 dakika bekle
```

Grafana → Explore → Tempo → TraceQL: `{name="lease.takeover"}`. Açılan trace'te
`replay.previous_worker_id` ölen worker'ı gösterir. Ölen worker'ın kendi
span'leri **yok**: göndermeye fırsatı olmadı.

**Onay:** `--model payment --tool fake_payment` ile oluştur, bir süre bekle,
`replay approvals approve $id`. Trace'te `run.work` iki parça, arada
`approval.decided`.

**Kapatmak:** `docker compose --profile obs stop`.

## Testler (`tests/integration/test_telemetry.py`)

| Test | Ne kanıtlıyor? |
|---|---|
| `test_a_run_is_one_trace_across_two_workers` | Tek trace, iki worker, doğru üst-alt |
| `test_the_trace_travels_through_the_queue` | create → publish → work zinciri, bekleme süresi |
| `test_a_failed_publish_is_visible` | Redis yokken span hatalı, satır duruyor |
| `test_a_message_cannot_move_a_run_to_another_trace` | Trace'i Postgres belirler |
| `test_a_takeover_shows_who_was_replaced` | Devralma görünür ve sayılır |
| `test_no_content_reaches_spans_or_metrics` | Prompt, argüman, hata mesajı sızmaz |
| `test_labels_stay_few` | `run_id` ve uydurma tool adı etiket olmaz |
| `test_tokens_and_cost_are_counted` | Token × fiyat |
| `test_a_run_created_without_telemetry_gets_a_trace` | Trace ilk claim'de başlar |
| `test_health_numbers` | Zamanı gelmemiş retry gecikme sayılmaz |

Testler collector kullanmaz; span'ler bellekte toplanır. Collector → Tempo →
Grafana yolunu ben bir kez elle denedim, CI denemiyor.

## Journal sorusu: Bir üretim sorununu ilk hangi grafikten fark ederdim?

Taslak cevap: **Outbox lag** ve **başarısız run oranı**. İlki "hiçbir iş
ilerlemiyor"u, ikincisi "işler ilerliyor ama bozuluyor"u gösterir. Kendi
cümlelerinle yeniden yaz.

## Bilinen sınırlar

- Ölen process'in gönderilmemiş span ve sayaçları kaybolur.
- Maliyet tahmindir; örnek fiyatlar **uydurma** (`examples/prices.yaml`).
- Yeni bir serinin ilk artışı hız grafiklerinde görünmez.
- Alarmlar yalnız görünür, kimseye bildirim gitmez.
- Grafana girişsiz; port yalnız bu makineye açık.
- Tempo verisi container silinince gider.
- Ekran görüntüleri README'de (`docs/images/`).
