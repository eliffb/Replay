# Hafta 2: dosya dosya ne yapıyor?

Akış: `examples/run_agent.py` → `worker/agent_loop.py` → `llm/mock.py` →
`mock_llm/server.py`. Model tool isterse döngü `tools/registry.py` üzerinden
çalıştırır.

## LLM katmanı (`src/replay/llm/`)

| Dosya | Ne yapar? |
|---|---|
| `types.py` | Ortak dil: istek, yanıt, mesaj, tool çağrısı, token sayıları. Geçersiz birleşimleri reddeder |
| `client.py` | `LLMClient` arayüzü: tek metot, `complete()` |
| `errors.py` | Hataları ayırır: tekrar denenebilir ve denenemez |
| `http.py` | HTTP isteği gönderir; timeout ve durum kodlarını bu hatalara çevirir |
| `mock.py` | `MockClient`: mock sunucuyla konuşur |
| `gemini.py` | Bizim formatı Gemini formatına ve geri çevirir |

## Tool'lar (`src/replay/tools/`)

| Dosya | Ne yapar? |
|---|---|
| `registry.py` | Tool tanımı ve kayıt merkezi. Argümanları doğrular, sonra çalıştırır |
| `builtin.py` | Üç sahte tool: `echo`, `fake_http_get`, `sandbox_write_file` |

## Döngü

| Dosya | Ne yapar? |
|---|---|
| `src/replay/worker/agent_loop.py` | Modele sorar, tool'ları çalıştırır, sınırları uygular, event üretir |
| `src/replay/events.py` | `ToolResulted.is_error` ve `RunSucceeded` eklendi |

## Mock sunucu (`mock_llm/`)

| Dosya | Ne yapar? |
|---|---|
| `server.py` | Sahte LLM: senaryodaki sıradaki cevabı döndürür; gecikme ve hata ekleyebilir |
| `scenarios/single_tool.yaml` | A: bir tool, sonra cevap |
| `scenarios/tool_error.yaml` | B: tool hata verir |
| `scenarios/max_steps.yaml` | C: model hiç durmaz |
| `scenarios/flaky.yaml` | Rastgele gecikme ve hatalar |

## Örnek ve testler

| Dosya | Ne yapar? |
|---|---|
| `examples/run_agent.py` | Agent'ı bir kez çalıştırıp event'leri yazdırır |
| `tests/integration/test_agent_scenarios.py` | Döngüyü uçtan uca test eder |
| `tests/unit/test_llm_clients.py` | Hata sınıflandırma ve Gemini çevirisi |
| `tests/unit/test_tool_registry.py` | Argüman doğrulama ve sandbox'tan kaçış engeli |

## Ayarlar

| Dosya | Değişiklik |
|---|---|
| `pyproject.toml`, `uv.lock` | Yeni paketler; `psycopg` çalışma bağımlılığı oldu; test ayarları |
| `compose.yaml` | `ai` profili: mock sunucu servisi |
| `Dockerfile` | `mock_llm` imaja eklendi |
| `.github/workflows/ci.yml` | mypy `mock_llm` ve `examples`'ı da kontrol ediyor |

Boş `__init__.py` dosyaları klasörleri Python paketi yapar.
