# 24 — Sağlayıcı adaptörleri ve gerçek model düzeltmeleri (Hafta 13)

## Neden
Hafta 12'de gerçek Gemini ile ilk deneme yapıldı ([gercek_model_denemesi.md](../gercek_model_denemesi.md)).
Beş eksik çıktı; sonra "sistem modelden bağımsız mı?" sorusu üzerine OpenAI ve Anthropic
adaptörleri eklendi. Karar kaydı: `docs/adr/013-provider-adapters.md`.

## Fikir: motor tarafsız, adaptör çevirmen
Motor yalnızca `LLMRequest` / `LLMResponse` bilir. Her sağlayıcının kendi tel formatı vardır
(Gemini `contents/parts`, OpenAI `messages/tool_calls`, Anthropic `content blocks`). Adaptör
sadece çeviri yapar; motor değişmez. Sağlayıcıya özel, geri gönderilmesi gereken veri
(Gemini `thoughtSignature`) opak `provider_metadata` içinde taşınır.

| Dosya | Görev |
|---|---|
| `llm/factory.py` | `LLM_PROVIDER` + anahtarlar → doğru istemci; yazım hatasında başlangıçta durur |
| `llm/openai_compat.py` | Chat Completions; `OPENAI_BASE_URL` ile Ollama/vLLM de |
| `llm/anthropic.py` | Messages API; `anthropic-version` başlığı |
| `llm/check.py` + `replay llm check` | tek küçük istek: anahtar ve model çalışıyor mu |

## Beş düzeltme
1. **Model listesi yanıltıcı** → `llm check` gerçek istek atar; liste kanıt değildir. 404 artık `LLMNotFoundError` (yeniden denenmez).
2. **`runs show` nedeni gizliyordu** → `RunState.error_message` (RunFailed/RunDead'den; RunRequeued temizler), API ve SDK taşır, CLI `why:` basar.
3. **Yanlış anahtar** → Gemini 400 + `API_KEY_INVALID` artık `LLMAuthError`.
4. **Telemetri kapalıyken gürültü** → `collector_reachable` ile önce yokla; yoksa tek uyarı. Export zaman aşımı 5 sn.
5. **Sabit zaman aşımı** → `REPLAY_LLM_TIMEOUT`, geçersizse worker başlangıçta çıkar.

## Dürüst sınır
OpenAI ve Anthropic adaptörleri **gerçek servise karşı denenmedi**; testleri sağlayıcıların
belgelenmiş formatından elle yazıldı. README bunu açıkça söyler. Gerçek anahtarınızla
`replay llm check` çalıştırmadan "çalışıyor" denemez.

## Testler
`test_llm_openai.py`, `test_llm_anthropic.py`, `test_llm_factory.py`, `test_llm_check.py`,
`test_telemetry_probe.py`, `test_fold.py` (error_message), `test_llm_clients.py` (404, Gemini auth),
`test_sdk.py` (`why:` ve `llm check` CLI).

## Dikkat: anahtarlar worker ortamında
Anahtarlar olay günlüğüne yazılmaz ama worker'ın ortam değişkenlerini okuyabilen herkes görür.
