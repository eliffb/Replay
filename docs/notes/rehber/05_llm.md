# Rehber 05: LLM katmanı

Amaç: Agent döngüsü hangi sağlayıcıyla (mock, Gemini, ileride Claude/OpenAI)
konuştuğunu **bilmesin**.

```
agent_loop ──▶ LLMClient (Protocol)
                  ├── MockClient   ──HTTP──▶ mock_llm/server.py (YAML senaryolar)
                  └── GeminiClient ──HTTP──▶ Google generateContent
```

## 1. Ortak dil: `llm/types.py`

| Model | Alanlar | Doğrulama |
|---|---|---|
| `ToolCall` | `id`, `name`, `arguments`, `provider_metadata` | id/name boş olamaz |
| `Message` | `role` (user/assistant/tool), `content`, `tool_calls`, `tool_call_id`, `is_error` | tool mesajı `tool_call_id` ister; `tool_calls` yalnız assistant'ta |
| `ToolSpec` | `name`, `description`, `parameters` (JSON Schema) | |
| `LLMRequest` | `model`, `max_tokens`, `system`, `messages` (en az 1), `tools` | |
| `Usage` | `input_tokens`, `output_tokens`, `total_tokens` (property) | ≥ 0 |
| `LLMResponse` | `stop_reason`, `content`, `tool_calls`, `usage` | `tool_use` ⇒ en az 1 çağrı; `end_turn` ⇒ çağrı yok; id'ler benzersiz |

`stop_reason` üç değer: `end_turn` (bitti), `tool_use` (tool istiyor),
`max_tokens` (cevap kesildi).

**`provider_metadata`:** Sağlayıcıya özel, bizim anlamadığımız ama bir sonraki
istekte geri göndermemiz gereken veri (Gemini'nin `thoughtSignature`'ı).
Agent döngüsü bunu okumaz, sadece taşır.

`model_validator(mode="after")`: Alanlar tek tek doğrulandıktan sonra
**alanlar arası** kuralı kontrol eder. Bozuk cevap içeri hiç girmez.

## 2. Arayüz: `llm/client.py`

```python
class LLMClient(Protocol):
    async def complete(self, request: LLMRequest) -> LLMResponse: ...
```

Tek metot. Testte `CountingLLM`, `FrozenLLM` gibi sahte istemciler yazmak bu
yüzden kolay.

## 3. Hatalar: `llm/errors.py`

```
LLMError
 ├── RetryableLLMError          (tekrar denemek işe yarayabilir)
 │    ├── LLMTimeoutError
 │    ├── LLMConnectionError
 │    ├── LLMRateLimitError     (429, retry_after)
 │    └── LLMServerError        (5xx)
 └── NonRetryableLLMError       (tekrar denemek anlamsız)
      ├── LLMBadRequestError    (4xx)
      ├── LLMAuthError          (401/403)
      └── LLMInvalidResponseError
```

**Neden şimdiden ayrıldı?** Hafta 5'te retry/backoff gelecek. "Hangisi tekrar
denenir?" sorusunun cevabı **hatanın tipinde** olsun, retry kodunda string
karşılaştırma olmasın. Şu an agent döngüsü her `LLMError`'da run'ı
`RunFailed` ile bitiriyor.

## 4. HTTP: `llm/http.py` → `post_json`

HTTP durum kodlarını bizim hatalarımıza çeviren tek yer:

| Durum | Hata |
|---|---|
| `httpx.TimeoutException` | `LLMTimeoutError` |
| `httpx.TransportError` | `LLMConnectionError` |
| 429 | `LLMRateLimitError` (+ `Retry-After` başlığı) |
| ≥ 500 | `LLMServerError` |
| 401, 403 | `LLMAuthError` |
| diğer ≠ 200 | `LLMBadRequestError` |
| JSON değil | `LLMInvalidResponseError` |

Her adapter bunu kullanır; sınıflandırma bir kez yazılır.

## 5. Adapter'lar

**`MockClient`:** `POST /v1/generate`, gövde = bizim `LLMRequest`, cevap =
bizim `LLMResponse`. Çeviri yok, çünkü mock sunucu bizim formatımızı konuşuyor.

**`GeminiClient`:** Bizim formatı Gemini'ninkine çevirir (`to_gemini_request`)
ve geri çevirir (`_parse`). Farklar: rol adları (`model` vs `assistant`),
tool çağrısı `functionCall` parçası, Gemini çağrı id'si vermediği için
`IdGen` ile id üretilir, API anahtarı URL'de değil başlıkta (loglara düşmesin).

`httpx.AsyncClient` dışarıdan verilir: bağlantı havuzu, `base_url` ve
kapatma çağıranın sorumluluğu. Testte `ASGITransport` verip mock sunucuyu
ağ olmadan, aynı process içinde çalıştırabiliyoruz.

## 6. Mock sunucu: `mock_llm/server.py`

FastAPI uygulaması. İsteğin `model` alanı **senaryo dosyasını** seçer:
`model="single_tool"` → `scenarios/single_tool.yaml`.

```yaml
turns:
  - tool_calls: [{ name: echo, arguments: { text: "hello" } }]
  - content: "The tool said: hello"
```

**En zekice kısım: sunucu durum tutmaz.**

```python
index = sum(1 for m in request.messages if m.role == "assistant")
turn = scenario.turns[index]
```

Kaçıncı tur olduğu isteğin içindeki assistant mesajlarından hesaplanır. Aynı
isteği tekrar gönderirsen aynı cevabı alırsın. Çökme sonrası "kayıttaki
isteği yeniden gönder" davranışını test etmek için tam ihtiyacımız olan şey.

Senaryolar: `single_tool`, `max_steps` (hiç bitmez, `repeat_last`), `slow`
(gecikme), `flaky` (rastgele 429/500), `tool_error`. Ayarlar: gecikme
dağılımı (fixed/uniform/lognormal), hata oranları, `MOCK_SEED` ile tekrar
üretilebilir rastgelelik, `pad_content_chars` ile büyük cevaplar.

Tool çağrısı id'leri `call_{tur}_{n}`: tekrarlanan turda bile benzersiz.

**Hafta 9:** istemcilerin `provider` adı event'e yazılır. Mock senaryoları
`variants` ile system prompt'a göre farklı davranabilir (`triage.yaml`).

## Kendin yaz

1. `post_json`'ı ezberden yaz (hata sınıflandırması dahil).
2. Yeni bir senaryo yaz: önce `echo`, sonra `fake_http_get`, sonra cevap.
   `uv run replay runs create "x" --model <adın>` ile çalıştır, event'leri say.
3. `LLMResponse._check_tool_calls`'u ezberden yaz.

## Sorular

1. Agent döngüsü `GeminiClient`'ı import ediyor mu? Neden önemli?
2. Mock sunucu tur sayısını kendi içinde tutsaydı çökme testleri nasıl bozulurdu?
3. 429 ile 400 neden farklı sınıflar?
4. Gemini API anahtarı neden URL'de değil başlıkta?

<details><summary>Cevaplar</summary>

1. Hayır, yalnız `LLMClient` protokolünü biliyor. Sağlayıcı eklemek veya
   değiştirmek döngüye dokunmadan yapılır. Hangi istemcinin kullanılacağına
   `worker/main.py` karar verir.
2. Worker LLM'e gidip cevabı kaydedemeden ölürse, devam eden worker aynı
   isteği gönderir. Durum tutan sunucu bunu "bir sonraki tur" sanar ve yanlış
   cevap verir.
3. 429'da biraz bekleyip tekrar denemek işe yarar. 400'de istek bozuk,
   tekrarı yine başarısız olur. Hafta 5'teki retry mantığı bu ayrıma dayanacak.
4. URL'ler log'lara, proxy kayıtlarına ve hata mesajlarına düşer. Başlıklar
   genelde loglanmaz.

</details>
