# Hafta 5 notları: kavramlar

Kodun anlatımı: [week5_mimari.md](week5_mimari.md). Adım adım:
[rehber 16](rehber/16_idempotency_retry_dlq.md).

## Temel sorun: kapanmayan pencere

```
ödeme servisini çağır  ──▶ para çekildi
                           ✗ worker ölür
sonucu veritabanına yaz    (hiç olmadı)
```

Dış dünyadaki etki ile bizim veritabanımız **aynı transaction'a giremez**.
Sırayı nasıl seçersen seç arada bir pencere kalır:

| Sıra | Arada çökersen |
|---|---|
| Önce kaydet "yaptım", sonra yap | Yapılmamış iş yapılmış sanılır |
| Önce yap, sonra kaydet | Yapılmış iş tekrar yapılabilir |

Çözüm pencereyi kapatmak değil, **belirsizliği tanımak**: önce "yapmak
üzereyim" yaz. Bu kayıt sonuçsuz kaldıysa durum `UNKNOWN`'dır ve tool'a göre
karar verilir.

## Terimler

| Terim | Anlamı | Projede |
|---|---|---|
| **Idempotency** | Aynı işi iki kez yapmak bir kez yapmakla aynı sonucu verir | `Tool.idempotent` |
| **Idempotency key** | Bir işlemin her denemesinde aynı kalan kimlik. Karşı servis tekrarı bununla eler | `sha256(run_id, step_no, tool_call_id)` |
| **Reconciliation** (mutabakat) | Karşı tarafa "bu oldu mu?" diye sormak | `Tool.reconcile` |
| **UNKNOWN** | Olup olmadığı bilinmiyor. Hata değil, ayrı bir durum | `tool_executions.status` |
| **Claim** | İşi yapmadan önce "benim, başlıyorum" kaydı | `tool_executions.claim` |
| **Retry** | Geçici hatada tekrar deneme | `RetryScheduled` |
| **Exponential backoff** | Bekleme her denemede ikiye katlanır: 1, 2, 4, 8... | `retry.backoff_seconds` |
| **Jitter** | Beklemeye rastgelelik. "Full jitter": 0 ile tavan arasında herhangi bir değer | aynı fonksiyon |
| **Retry fırtınası** | Herkes aynı anda tekrar deneyip servisi yine çökertir. Jitter bunu önler | |
| **Retry budget** | En fazla deneme sayısı | `max_attempts = 5` |
| **DLQ** (dead letter queue) | Vazgeçilen işlerin bekletildiği yer | `dead_letters`, `replay dlq` |
| **Poison message / run** | Her işleyeni çökerten iş | stall sayacı |
| **Token bucket** | Kova saniyede N jeton dolar, her istek bir jeton alır | `llm/ratelimit.py` |
| **Lua script** | Redis içinde bölünmeden çalışan küçük program | token bucket |
| **Fail open / fail closed** | Bileşen bozulunca geçir / engelle | Rate limiter fail open, fencing fail closed |
| **Effectively-once** | En az bir kez teslim + idempotent işleme + belirsizde güvenli davranış | I2 |

## Hangi hata tekrar denenir?

| Hata | Karar | Neden |
|---|---|---|
| LLM timeout, bağlantı, 429, 5xx | Tekrar | Geçici; LLM'in yan etkisi yok |
| LLM 400, 401 | `RunFailed` | Aynı istek yine başarısız olur |
| `RetryableToolError` | Tekrar | Tool "hiçbir şey olmadı" diyor |
| Diğer `ToolError` | Modele hata olarak dön | Model düzeltebilir |
| İdempotent tool timeout | Modele hata olarak dön | Tekrar çağrılsa da zararsız |
| İdempotent olmayan tool timeout | `UNKNOWN` | Olmuş olabilir! Modele "hata" dersen tekrar çağırır |

Son satır en ince nokta: timeout "olmadı" demek **değildir**.

## UNKNOWN politikası

```
UNKNOWN
 ├─ tool idempotent mi?     evet → aynı key ile tekrar çalıştır
 ├─ reconcile var mı?       evet → sor: olmuş → sonucu kaydet
 │                                      olmamış → çalıştır
 └─ ikisi de yok            → insana sor (waiting_approval)
```

## Değişmez (invariant)

| | Kural | Test |
|---|---|---|
| I2 | Yan etki iki kez görünmez; belirsizse körlemesine tekrar yok | `test_i2_hundred_kills_no_double_side_effect`, `test_t7_*` |

## Kaynaklar (plandan)

- Stripe, "Designing robust and predictable APIs with idempotency":
  <https://stripe.com/blog/idempotency>
- AWS Builders' Library, "Timeouts, retries, and backoff with jitter":
  <https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/>
- *Designing Data-Intensive Applications*, Bölüm 8 ve 11

Bu linkleri bu sefer açıp okumadım; açılmazsa başlıkla ara.

## Günlük sorusu (plandan)

"Tamamen güvenli olamayan yer neresi? Onu nasıl yönetiyorum?"

## Mülakat soruları

1. Exactly-once yan etki mümkün mü? Biz neyi garanti ediyoruz, neyi etmiyoruz?
2. Idempotency key neden `run_id + step_no + tool_call_id`'den üretiliyor,
   rastgele UUID değil?
3. Claim ile yan etki arasında çökersen ne olur? Yan etki ile kayıt arasında?
   İkisini ayırt edebiliyor muyuz?
4. Timeout neden "başarısız" sayılamaz?
5. Jitter olmasa ne olur?
6. Retry neden worker içinde `sleep` ile değil?
7. DLQ neden gerekli? Sonsuza kadar denemek neden kötü?
8. Rate limiter Redis yokken neden izin veriyor?
