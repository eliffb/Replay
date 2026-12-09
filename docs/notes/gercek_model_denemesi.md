# Gerçek model denemesi (Gemini), 2026-12-09

İlk kez gerçek bir modelle koşuldu. Ayrı bir veritabanı (`replay_real`), ayrı Redis
veritabanı (5), yerel süreçler. Toplam harcama: yaklaşık 91 bin token
(`gemini-3.5-flash` 27 bin, `gemini-3.5-flash-lite` 64 bin), yani birkaç sent.

## Sonuçlar

| Aşama | Sonuç |
|---|---|
| Duman: model → `echo` → model | Çalıştı. 2 çağrı, 3 sn, 255 token |
| Ağsız playback (anahtarsız, proxy bozuk) | **Birebir aynı**, 13 olay |
| Yeni sistem prompt'uyla re-execution | Fark gerçek cevaplarda anlamlı: `I have echoed...` → `Hello received successfully.` |
| Örnek agent, 4 issue × 5 tekrar × 2 model | `flash`: 20/20 beklenen etiket. `flash-lite`: #3'te 5'te 3 `feature` (beklenen `question`), diğerleri tutarlı |
| 30 ve 150 eşzamanlı run, hız sınırı yok | 30 run 2,4 sn; 150 run 7,2 sn; hepsi `succeeded`; **429 hiç gelmedi** |
| Ödeme + onay + worker ödemeden hemen sonra öldü (`after:side-effect`) | Çıkış 137; `payments.log` 1 satır, devralmadan sonra hâlâ 1; run `succeeded`; model çağrısı tekrarlanmadı (2 istek) |
| Yanlış anahtar | Run `failed`, yeniden denenmedi (doğru) |
| Yanlış / kapalı model adı | Aynı |

Model çağrısı gecikmesi (olay zaman damgalarından, yük altında):

| Model | p50 | p95 | Run başına çıktı token (ort.) |
|---|---|---|---|
| `gemini-3.5-flash-lite` | 0,5 sn | 1,8 sn | 31 |
| `gemini-3.5-flash` | 2,9 sn | 5,7 sn | 529 (çoğu "düşünme" tokenı) |

## Bulgular

**Durum (Hafta 13):** 1–5 düzeltildi ve gerçek Gemini ile doğrulandı; 6–8 açık.
Düzeltmeler [rehber/24](rehber/24_saglayici_adaptorleri.md) içinde.

1. **Model listesi yanıltıcı.** `GET /models` 2.5 modellerini listeliyor ama yeni
   kullanıcılar için kapalı: çağrı 404 dönüyor, mesaj "no longer available to new
   users". Motor mesajı kaydediyor ama...
2. **`replay runs show` hata mesajını göstermiyor**, yalnızca sınıf adını
   (`LLMBadRequestError`). Gerçek neden `RunFailed.error_message`'ta duruyor.
3. **Yanlış anahtar `LLMBadRequestError` olarak sınıflanıyor**, `LLMAuthError`
   olarak değil: Gemini bu durumda 400 + `API_KEY_INVALID` döndürüyor.
4. **Telemetri toplayıcı kapalıyken** (`.env`'de `OTEL_EXPORTER_OTLP_ENDPOINT` açık)
   worker bağlantı hatalarıyla dolu loglar basıyor ve çıkışta yaklaşık 17 sn bekliyor.
5. **Gemini zaman aşımı sabit (60 sn)**, ayarlanamıyor.
6. **Düşünme tokenları maliyeti belirliyor.** `flash` çağrı başına ortalama 529
   çıktı token harcıyor; `max_total_tokens` ve fiyat tablosu buna göre ayarlanmalı.
   `examples/prices.yaml` uydurma fiyatlar içeriyor.
7. **429 yolu hâlâ yalnız mock ile test edildi**; bu anahtarın kotası gerçek 429'u
   tetikletmedi.
8. **Örnek veri belirsiz:** #3 ("Verimi nasıl dışa aktarırım?") hem `question` hem
   `feature` olabilir; model-tutarlılığı ölçerken net örnekler gerekir.

## Çalıştırılan komutlar (özet)

```bash
DATABASE_URL=.../replay_real LLM_PROVIDER=gemini OTEL_EXPORTER_OTLP_ENDPOINT= \
  uv run replay runs create "..." --model gemini-3.5-flash-lite --tool echo --max-steps 4
uv run replay worker --once
uv run replay playback <run>             # anahtarsız, ağsız
uv run replay rerun <run> --system "..." # gerçek çağrılar
uv run python examples/issue_triage/agent.py --model gemini-3.5-flash --yes
REPLAY_CRASH_AT=after:side-effect uv run replay worker --once   # ödemeden sonra öl
```

Anahtar `.env`'de (git'e girmez); hiçbir çıktıya basılmadı.


## İkinci deneme: Anthropic (`claude-haiku-5-5`), 2026-12-09

Aynı yöntem (ayrı veritabanı `replay_real2`, yerel API + publisher + worker), ardından
Docker prod yığını. Harcama birkaç bin token.

| Aşama | Sonuç |
|---|---|
| `replay llm check` | `ok`, 0,85 sn, 18 in / 4 out |
| Var olmayan model | `LLMNotFoundError` (404, sağlayıcının mesajıyla) |
| Yanlış anahtar | `LLMAuthError` (401) |
| Duman: model → `echo` → model | Çalıştı: `tool_use`/`tool_result` formatı **gerçek servisle doğrulandı** |
| Issue triage, 4 issue × 3 tekrar | 12/12 beklenen etiket, tur arası tutarlı (`bug`, `feature`, `question`, `needs-info`) |
| Ağsız playback (anahtarsız, proxy bozuk) | Birebir aynı, 13 olay |
| Re-execution, yeni system prompt | `label: question` → `Question`, fark ilk satırdan gösterildi |
| Ödeme + onay + worker ödemeden hemen sonra öldü | `payments.log` 1 satır, devralma sonrası hâlâ 1; run ~40 sn sonra `succeeded` (lease + claim) |
| Docker prod yığını, `LLM_PROVIDER=anthropic` | `llm check` ve gerçek run konteynerde çalıştı |
| `deploy/smoke.sh` (temiz imaj) | geçti |

Bulunan: `examples/run_agent.py` Gemini'ye sabitlenmişti; factory'ye bağlandı.
Henüz denenmeyen: OpenAI-uyumlu adaptör (anahtar/Ollama yok) ve gerçek 429.

## Üçüncü deneme: OpenAI formatı, Gemini'nin uyumluluk uç noktasında

OpenAI'nin kendisi için anahtar yok; ama Gemini `https://generativelanguage.googleapis.com/v1beta/openai`
adresinde OpenAI Chat Completions formatını konuşuyor. `LLM_PROVIDER=openai` ile:

| Aşama | Sonuç |
|---|---|
| `llm check` | `ok`, 0,67 sn |
| Araç çağrısı (`echo`) | İlk denemede **400**: "Function call is missing a thought_signature". Uç nokta, araç çağrısındaki `extra_content` alanını bir sonraki istekte geri istiyor. |
| Düzeltme | `extra_content` artık `ToolCall.provider_metadata`'da saklanıp geri gönderiliyor (Gemini adaptöründeki `thoughtSignature` ile aynı fikir). Run `succeeded`. |

Yani OpenAI-uyumlu adaptör artık bir gerçek servisle denendi, ama OpenAI'nin kendisiyle,
Ollama ve vLLM ile **hâlâ denenmedi**. Gerçek 429 da tetiklenmedi.

## Dördüncü deneme: Ollama, OpenAI hesabı, gerçek 429

| Aşama | Sonuç |
|---|---|
| Ollama `qwen2.5:0.5b`, `llm check` | `ok` (ilk yükleme 39 sn) |
| Ollama `qwen2.5:0.5b`, araç çağrısı (`echo`) | Run `succeeded`, 423 token |
| Ollama `llama3:8b`, araç çağrısı | 400 "does not support tools": model araç desteklemiyor, run net mesajla `failed` (adaptör hatası değil, model sınırı) |
| OpenAI (`gpt-4o-mini`, `gpt-4.1-mini`) | Hesapta kredi yok: **429** `insufficient_quota`. Tamamlama yapılamadı, yani OpenAI ile gerçek cevap görülmedi. |
| Anthropic'e 200 paralel istek | 126-139'u 429 (`rate_limit_error`, eşzamanlı istek sınırı); cevapta `retry-after` **yok**, yalnızca `x-should-retry: true` |
| Motor, yağmur sürerken 60 run, 3 worker | 7 kez 429 → `RetryScheduled` (`LLMRateLimitError`), **60/60 `succeeded`** |

**Bulgu: kota bitti ≠ hız sınırı.** OpenAI "kredi yok"u da 429 ile söylüyor; motor bunu
yeniden denenebilir sayıyordu, ama beklemek çözmez. `LLMQuotaError` (yeniden denenmez)
eklendi ve `llm check` artık bunu doğru adla gösterir.

**Eksik:** OpenAI'nin gerçek cevabıyla bir tamamlama (hesaba kredi eklenince tekrar denenebilir),
vLLM. Kurulum hatası dersi: eski bir API süreci aynı portu tutuyordu ve run'lar yanlış
veritabanına gitti; deney öncesi eski süreçler kapatılmalı.
