# Hafta 8: Kavramlar (gözlemlenebilirlik)

Bu not genel bilgime dayanıyor; planın okuma listesindeki kaynakları
(OpenTelemetry, Grafana/Tempo dokümanları, Google SRE Book) senin yerine okuyup
doğrulamadım. Onları okurken burayı kontrol listesi gibi kullan.

## 1. Üç sinyal

| Sinyal | Cevapladığı soru | Örnek |
|---|---|---|
| **Log** | Tam o anda ne oldu? | "Taking over run X from Y" |
| **Metrik** | Genel gidişat ne? Ne kadar, ne sıklıkta? | dakikada kaç run, p95 gecikme |
| **Trace** | Bu tek iş nereden geçti, zaman nerede harcandı? | bir run'ın yolculuğu |

Metrik sorunu **fark ettirir**, trace **yerini gösterir**, log **ayrıntıyı** verir.

Projede dördüncü bir kayıt daha var: **event log**. O telemetri değil, gerçeğin
kendisi. Telemetri kaybolabilir; event log kaybolamaz.

## 2. Trace ve span

- **Span:** adı, başlangıcı, bitişi, öznitelikleri olan tek bir iş parçası.
- **Trace:** aynı `trace_id`'yi taşıyan, üst-alt ilişkisiyle bağlı span'ler.
- **Context propagation:** "ben hangi trace'in parçasıyım" bilgisini bir
  sonraki process'e vermek. Standart biçimi `traceparent`:

```
00-<trace_id 32 hex>-<üst span_id 16 hex>-01
```

Bizde iki yerde: asıl kayıt Postgres'te (`runs.traceparent`), bir kopyası da
outbox satırında ve Redis mesajında.

## 3. OpenTelemetry: API ve SDK ayrımı

- **API:** kodun çağırdığı arayüz. Tek başına hiçbir şey yapmaz.
- **SDK:** span'leri toplayıp gönderen kısım. Process açılırken kurulur.

Sonuç: endpoint ayarlı değilse enstrümantasyon bedava ve etkisiz.

**Collector:** uygulamalar tek yere gönderir; o da trace'i Tempo'ya, metriği
Prometheus'a dağıtır. Backend değişirse uygulama değişmez.

## 4. Metrik türleri

| Tür | Ne? | Örnek |
|---|---|---|
| Counter | Yalnız artar | biten run sayısı |
| Gauge | O anki değer, iner çıkar | DLQ derinliği |
| Histogram | Değerlerin kovalara dağılımı | adım süresi → p95 |

**Neden p95, neden ortalama değil?** 99 istek 0,1 sn, 1 istek 60 sn ise
ortalama 0,7 sn: kimsenin yaşamadığı bir sayı. p95 "isteklerin %95'i bundan
hızlı" der. Histogramdan hesaplanan yüzdelik **yaklaşıktır**: kovanın içinde
tahmin yapılır.

**Counter'ı nasıl okursun?** Ham değer process başlayınca sıfırlanır. Bu yüzden
`rate()` / `increase()` ile artışa bakılır.

## 5. Kardinalite

Her farklı etiket değeri yeni bir zaman serisidir. `run_id`'yi etiket yaparsan
her run yeni seri açar ve Prometheus'un belleği biter.

Kural: etiket değerleri **az ve önceden bilinen** olmalı. Tek bir run'ı
arıyorsan metrik değil trace kullanılır. Dışarıdan gelen her şey (model adı,
tool adı, kullanıcı adı) şüphelidir.

## 6. RED yöntemi

Bir servisi izlemenin kısa yolu: **R**ate (ne kadar iş), **E**rrors (kaçı
başarısız), **D**uration (ne kadar sürüyor). Biz run'lara uyguladık. Üstüne
bu projeye özgü iki grup: maliyet ve kuyruk/kurtarma sağlığı.

## 7. Alarm

İyi alarm: insanın bir şey **yapması** gerektiğinde çalar. "CPU yüksek" yerine
"mesajlar Redis'e ulaşmıyor". `for: 5m` anlık sıçramaları eler. Verinin hiç
gelmemesi de alarmdır (`absent`): ölü bir publisher "outbox lag = 0" bile diyemez.

## 8. Telemetri de bir sızıntı yolu

Trace'ler başka sistemlere kopyalanır ve çok kişi görür. Prompt, tool argümanı
ya da exception mesajını span'e yazmak, Hafta 6'daki gizlemeyi boşa çıkarır.

## Mülakat soruları

1. Metrik ile trace'i ne zaman kullanırsın?
2. `run_id` neden metrik etiketi olamaz ama span özniteliği olabilir?
3. Worker `kill -9` yerse span'lerine ne olur?
4. Bir iş iki process'ten geçiyorsa trace nasıl kopmaz?
5. Publisher ölürse "outbox lag > 60" alarmı neden yetmez?

<details><summary>Cevaplar</summary>

1. "Genelde bir sorun var mı?" metrik; "bu iş neden yavaş?" trace.
2. Metrikte her değer ayrı seri olur ve sürekli tutulur; span tek bir kayıttır,
   arama için indekslenir ve süresi dolunca silinir.
3. Bitmiş ama gönderilmemiş ve henüz bitmemiş olanlar kaybolur.
4. Context saklanır ya da mesajla taşınır; ikinci process onu üst context yapar.
5. Metriği üreten o. Veri gelmeyince koşul hiç doğru olmaz; `absent` gerekir.

</details>
