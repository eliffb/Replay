# Hafta 13 — Kavramlar

- **Adaptör (adapter):** tarafsız tipleri bir sağlayıcının tel formatına çeviren ince katman.
- **Factory:** ortamdan okuyup doğru istemciyi kuran tek yer; hatalı ayar başlangıçta yakalanır.
- **OpenAI-uyumlu:** Chat Completions formatını konuşan sunucular (OpenAI, Ollama, vLLM...). `OPENAI_BASE_URL` yeterli.
- **Hata sözlüğü:** 401/403 Auth, 404 NotFound, 429 RateLimit (retry_after), 5xx Server, diğerleri BadRequest.
- **Sağlık yoklaması:** telemetri açmadan önce collector'a bağlanmayı denemek.
- **Model listesi ≠ kanıt:** bir model listelenip yine de kullanılamayabilir; tek küçük istek gerçeği söyler.
