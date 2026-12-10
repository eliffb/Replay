# Hafta 13 — Mimari

```
worker / sdk.rerun / replay llm check
        │  provider_name(), build_client()
        ▼
   factory ──► MockClient | GeminiClient | OpenAIClient | AnthropicClient
                              │ post_json (ortak hata sınıflaması)
                              ▼
                         sağlayıcı HTTP API
```

Komutlar:

```bash
uv run replay llm check gemini-3.5-flash-lite
LLM_PROVIDER=openai OPENAI_BASE_URL=http://localhost:11434/v1 uv run replay llm check llama3
```

Sunucu kurulumu gerçekten yapıldı: rehber/25. Token: `REPLAY_API_TOKEN` (ADR-014). Sunucu: `deploy/VPS.md`, `docker-compose.caddy.yml`.

Ayrıntı: [rehber/24](rehber/24_saglayici_adaptorleri.md), ADR-013.
