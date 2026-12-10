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

## Gerçek denemede çıkan ders: uyumlu ≠ aynı
OpenAI formatını Gemini'nin uyumluluk uç noktasında denedik: araç çağrısı 400 verdi, çünkü
uç nokta `extra_content` içindeki `thought_signature`'ı geri istiyor. Çözüm: bilmediğimiz
sağlayıcı verisini `provider_metadata` içinde opak taşımak. Birim test bunu sabitliyor
(`test_vendor_extra_content_on_a_tool_call_comes_back`), ama bulgu ancak gerçek servisle çıktı.

## Gerçek 429 ve kota
Anthropic'e 200 paralel istekle gerçek 429 alındı (`retry-after` başlığı yok). Motor yük
altında 7 kez yeniden denedi, 60/60 run bitti. OpenAI ise kredi bitince de 429 döndü
(`insufficient_quota`): bu, beklemekle geçmez, o yüzden `LLMQuotaError` (yeniden denenmez)
olarak ayrıldı. Ders: durum kodu yetmez, gövdeye de bakılır.

## Anahtarı dosyadan okumak
`env()` artık `NAME_FILE` biçimini de tanır: `ANTHROPIC_API_KEY_FILE=/run/secrets/x` dosyadan
okur (Docker secret). `docker inspect` ve ortam listesinde görünmez. Compose dosyalarına henüz
bağlanmadı; kod ve test hazır (`tests/unit/test_settings_file.py`).

## Kurtarma gecikmesi neden kalıyor
Temiz kapanışta (SIGTERM) worker eylemi bitirip çıkar. Gecikme yalnız ani çökmede (kill -9, bellek
bitmesi) olur: ölü bir worker bildirim yapamaz, onu ancak lease ve mesaj zaman aşımı fark eder.
`REPLAY_LEASE_SECONDS` ve `REPLAY_CLAIM_IDLE_SECONDS` düşürülebilir, ama yavaş ama canlı bir
worker'ın işi yanlışlıkla alınır (fencing bunu güvenli yapar, yine de iş tekrarlanır).

## Kimlik doğrulama ve HTTPS (ADR-014)
- `src/replay/auth.py`: `REPLAY_API_TOKEN` doluysa `/healthz` hariç her istek token ister
  (Bearer ya da Basic parolası; tarayıcı panel için kutuyu kendisi açar). Karşılaştırma
  `secrets.compare_digest` ile, yani süreden bilgi sızmaz.
- SDK token'ı otomatik yollar. `deploy/smoke.sh` 401/401/200'ü kontrol eder.
- HTTPS uygulamada değil: `docker-compose.caddy.yml` + `deploy/Caddyfile`, rehber `deploy/VPS.md`.
- Sınır: tek ortak sır, hesap yok, hız sınırı yok. Gerçek sunucuda sonradan denendi: [25](25_sunucu_kurulumu.md).

## Dürüst sınır
Anthropic adaptörü gerçek servisle denendi (araç çağrısı, onay, ödeme+çökme, Docker). OpenAI
formatı Gemini'nin uyumluluk uç noktasında ve yerel Ollama'da denendi; OpenAI'nin kendisinde
hesapta kredi olmadığı için tamamlama görülemedi, vLLM denenmedi. Gerçek 429 Anthropic'te
tetiklendi ve motor toparladı. README bunu açıkça söyler.

## Testler
`test_llm_openai.py`, `test_llm_anthropic.py`, `test_llm_factory.py`, `test_llm_check.py`,
`test_telemetry_probe.py`, `test_fold.py` (error_message), `test_llm_clients.py` (404, Gemini auth),
`test_sdk.py` (`why:` ve `llm check` CLI).

## Dikkat: anahtarlar worker ortamında
Anahtarlar olay günlüğüne yazılmaz ama worker'ın ortam değişkenlerini okuyabilen herkes görür.
