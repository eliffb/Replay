# Hafta 2 notları: mimari ve kod

## Parçalar

```
run_agent (worker/agent_loop.py)
   │
   ├── LLMClient (llm/client.py)
   │      ├── MockClient   ──HTTP──▶ mock_llm/server.py ◀── scenarios/*.yaml
   │      └── GeminiClient ──HTTP──▶ Gemini API
   │
   ├── ToolRegistry (tools/registry.py) ──▶ echo, fake_http_get, sandbox_write_file
   │
   └── events listesi (events.py) ... şimdilik yalnızca bellekte
```

## Okuma sırası

1. `llm/types.py`: ortak dil.
2. `tools/registry.py`, sonra `tools/builtin.py`.
3. `worker/agent_loop.py`: her şeyin birleştiği yer.
4. `llm/errors.py`, `llm/http.py`, `llm/mock.py`.
5. `mock_llm/server.py`.
6. `llm/gemini.py`: en son; yalnızca çeviri.

## Bir adımda ne olur?

1. `StepStarted`
2. İstek kurulur, `LlmRequested` (isteğin tamamı kaydedilir)
3. `llm.complete()`, ardından `LlmResponded`
4. Yanıt mesaj listesine `assistant` olarak eklenir
5. `end_turn` ise `RunSucceeded`, biter
6. `tool_use` ise her tool için `ToolRequested`, çalıştır, `ToolResulted`
7. `StepCompleted`, başa dön

## Kararlar ve nedenleri

| Karar | Neden |
|---|---|
| Kendi mesaj formatımız | Döngü, testler ve ileride replay tek sağlayıcıya bağlı kalmasın |
| `extra="forbid"` | Yazım hatalı alan sessizce yutulmasın |
| `messages=list(...)` ile kopya | Kaydedilen istek, liste büyüyünce değişmesin |
| Tool'lar sırayla çalışır | Replay'de sıra aynı olmalı; paralellik sonra düşünülebilir |
| `side_effect`, `idempotent`, `reconcile` varsayılansız | Tool ekleyen bunları düşünmek zorunda |
| Argüman doğrulama registry'de | Handler geçersiz veri görmez |
| Şema kayıt anında kontrol edilir | Hata çalışma ortasında değil başlangıçta çıksın |
| Beklenmeyen exception'ın detayı modele gitmez | İç bilgi sızmasın; detay logda |
| Bütçe, tool'lardan **önce** kontrol edilir | Sonucu kullanılmayacak yan etki oluşmasın |
| Bitmiş cevap bütçeyi aşsa da kabul edilir | Parası ödendi, atmak anlamsız |
| Mock sunucu durumsuz | Tur, `assistant` mesajı sayısından bulunur. Aynı istek aynı cevabı verir; Hafta 3'te çökme sonrası tekrar için gerekli |
| Senaryo `model` alanıyla seçilir | Ek bir parametre gerekmez |
| `sandbox_write_file` yolu `resolve()` sonrası denetler | `..`, mutlak yol ve symlink hileleri elenir |
| Dosya yazma `to_thread` içinde | Event loop bloklanmasın |
| `provider_metadata` | Sağlayıcının geri istediği veri (Gemini `thoughtSignature`) döngüyü kirletmeden taşınır |
| Gemini anahtarı header'da | URL loglarına düşmesin |

## Testler neyi kanıtlıyor?

| Dosya | Kanıt |
|---|---|
| `integration/test_agent_scenarios.py` | A: tek tool. B: tool hatası. C: maksimum adım. Ek: bütçe, LLM hatası, yarım yanıt, bilinmeyen/çöken/yavaş tool |
| `unit/test_tool_registry.py` | Geçersiz argüman reddi, sandbox'tan kaçış engeli |
| `unit/test_llm_clients.py` | Hata sınıflandırma, Gemini çevirisi |

`httpx.ASGITransport` ağa çıkmadan FastAPI uygulamasını çağırır;
`httpx.MockTransport` ise cevabı testin içinde üretir.

## Denemen için

```powershell
# 1. terminal
uv run uvicorn mock_llm.server:app --port 8001
# 2. terminal
uv run python examples/run_agent.py
uv run python examples/run_agent.py tool_error
uv run python examples/run_agent.py max_steps
uv run python examples/run_agent.py flaky
```

Alıştırma: `mock_llm/scenarios/` içine, `sandbox_write_file` ile `../x.txt`
yazmaya çalışan bir senaryo ekle. Sunucuyu yeniden başlat (senaryolar açılışta
okunur). `ToolResulted` event'inde ne görmeyi bekliyorsun?

## Bilinen sınırlar

- Event'ler bellekte; process ölürse kaybolur (Hafta 3).
- Retry ve backoff yok; geçici hata da run'ı `failed` yapar (Hafta 5).
- İzin ve onay yok; kayıtlı her tool çağrılabilir (Hafta 6).
- `reconcile` alanı henüz kullanılmıyor (Hafta 5).
- Tool timeout'u `to_thread` içindeki işi **durduramaz**: model "zaman aşımı"
  görürken dosya yine de yazılabilir. Bu, `UNKNOWN` durumunun küçük bir örneği.
- Token bütçesi son çağrı kadar aşılabilir; harcama ancak yanıttan sonra bilinir.
- Gemini adapter'ı yalnızca sahte yanıtlarla test edildi, gerçek API ile
  denenmedi. `thoughtSignature` geri gönderme kuralı da dokümandan tam
  doğrulanamadı.

## Mülakat soruları

1. Yeni bir sağlayıcı eklemek için hangi dosyalara dokunursun?
2. Mock sunucu neden konuşma durumu tutmuyor?
3. İstek event'ine listenin kopyasını koymasaydın ne bozulurdu?
4. `asyncio.timeout` bir thread'i neden durduramaz?
