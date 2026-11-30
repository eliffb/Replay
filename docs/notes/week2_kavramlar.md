# Hafta 2 notları: kavramlar

Mesaj formatının JSON örnekleri: [week2_design.md](week2_design.md).
Kodun anlatımı: [week2_mimari.md](week2_mimari.md).

## LLM ve agent

| Terim | Anlamı |
|---|---|
| **LLM** | Metin alıp metin üreten model. **Durumsuzdur**: her çağrıda tüm geçmiş gider |
| **Token** | Modelin metni böldüğü parça. Ücret ve sınırlar token ile ölçülür |
| **Agent** | Sonraki adımı modelin seçtiği döngü |
| **Workflow** | Adım sırasını kodun belirlediği akış |
| **Tool (function) calling** | Model bir fonksiyonun adını ve argümanlarını ister; **çalıştıran senin kodundur** |
| **stop_reason** | Model neden durdu: `end_turn`, `tool_use`, `max_tokens` |
| **tool_call_id** | İsteği sonucuna bağlayan kimlik |
| **Durma koşulu** | Döngünün sonsuza gitmemesi: maksimum adım, token bütçesi |
| **Provider** | LLM hizmetini veren (Gemini, Anthropic, bizim mock) |

İki ayrı token sınırı var:
- `max_tokens`: **tek yanıtın** çıktı sınırı. Aşılırsa yanıt yarım kalır.
- `max_total_tokens`: **tüm run'ın** bütçesi (maliyet kontrolü).

## Tool güvenliği

| Terim | Anlamı | Örnek |
|---|---|---|
| **Yan etki (side effect)** | Dış dünyayı değiştirmek | e-posta göndermek |
| **Idempotent** | İki kez çalışması bir kez çalışmasıyla aynı sonucu verir | `set_name("Ali")` |
| **Reconcile** | "Bu işlem gerçekleşmiş miydi?" diye sorma yolu | ödeme durumu sorgusu |
| **JSON Schema** | Argümanların biçim kuralı; model hata yapabilir, çalıştırmadan doğrula |
| **Sandbox** | Tool'un dışına çıkamadığı sınırlı alan | tek bir klasör |
| **Path traversal** | `../../` veya mutlak yolla klasör dışına çıkma saldırısı |

Kural: **modelin gönderdiği her şey güvenilmez girdidir.**

## Hata yönetimi

| Terim | Anlamı |
|---|---|
| **Retryable** | Aynı istek sonra başarılı olabilir: timeout, 429, 5xx, bağlantı hatası |
| **Non-retryable** | Tekrar denemek boşuna: 400, 401, bozuk yanıt |
| **429** | Rate limit: "çok sık istek attın" |
| **Retry-After** | Sunucunun "şu kadar saniye bekle" başlığı |
| **Timeout** | Cevabı beklemekten vazgeçme süresi. Karşı taraf işlemi yine de yapmış olabilir |

Son cümle projenin en önemli fikirlerinden biri: timeout "olmadı" demek değil,
**"bilmiyorum"** demek.

İki farklı hata yolu:
- **Tool hatası** modele geri gider; model toparlayabilir, run devam eder.
- **LLM hatası** run'ı `failed` yapar; konuşacak model yoktur. (Retry Hafta 5'te.)

## Mimari kalıplar

- **Protocol (arayüz):** `LLMClient`, yalnızca `complete()` ister. Döngü hangi
  sağlayıcıyla konuştuğunu bilmez.
- **Adapter:** Dış sistemin dilini bizimkine çevirir (`GeminiClient`).
- **Registry:** Tool'ların ada göre tutulduğu tek merkez. Doğrulama (ve ileride
  izinler) tek kapıdan geçer.
- **Dependency injection:** `run_agent` ihtiyaçlarını parametre olarak alır;
  testte sahtesi verilir.
- **Mock / test double:** Gerçeğin yerine geçen sahte. Ücretsiz, hızlı,
  tekrarlanabilir; ama gerçeğin davranışını kanıtlamaz.

## Gecikme dağılımları (mock için)

- **fixed:** her istek aynı süre.
- **uniform:** iki sınır arasında eşit olasılık.
- **lognormal:** çoğu istek hızlı, az sayıda çok yavaş ("uzun kuyruk"). Gerçek
  servislere en yakını. `ms` medyan, `sigma` yayılma.
- **Seed:** Rastgeleliğin başlangıç değeri. Aynı seed aynı sırayı üretir
  (`MOCK_SEED` ortam değişkeni).

## Mülakat soruları

1. Tool'u model mi çalıştırır? Güvenlik açısından bunun sonucu ne?
2. Agent döngüsü hangi koşullarda durur?
3. Tool hatasını neden modele geri veriyorsun?
4. 429 ile 400 arasındaki fark, retry açısından ne?
5. Idempotent olmayan bir tool timeout verirse ne bilirsin, ne bilmezsin?
6. Mock ile test etmenin sınırı nedir?
