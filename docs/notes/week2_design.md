# Hafta 2 tasarım notu: sağlayıcıdan bağımsız mesaj formatı

Kesin tanım `src/replay/llm/types.py`. Örneklere ek alanlar: istekte isteğe bağlı
`system`; yanıt, mesaj ve tool çağrısında sağlayıcıya özel `provider_metadata`.

## 1. İstek

```json
{
  "model": "mock-1",
  "max_tokens": 1024,
  "messages": [
    { "role": "user", "content": "README'yi oku, kaç satır?" }
  ],
  "tools": [
    {
      "name": "read_file",
      "description": "Verilen yoldaki metin dosyasının içeriğini döndürür.",
      "parameters": {
        "type": "object",
        "properties": { "path": { "type": "string" } },
        "required": ["path"]
      }
    }
  ]
}
```

## 2. Yanıt A: model tool istiyor

```json
{
  "stop_reason": "tool_use",
  "content": null,
  "tool_calls": [
    { "id": "call_1", "name": "read_file", "arguments": { "path": "README.md" } }
  ],
  "usage": { "input_tokens": 120, "output_tokens": 25 }
}
```

## 3. İkinci istekteki messages listesi

`model`, `max_tokens` ve `tools` aynı kalır; liste büyür.

```json
[
  { "role": "user", "content": "README'yi oku, kaç satır?" },
  {
    "role": "assistant",
    "content": null,
    "tool_calls": [
      { "id": "call_1", "name": "read_file", "arguments": { "path": "README.md" } }
    ]
  },
  {
    "role": "tool",
    "tool_call_id": "call_1",
    "content": "# Replay\n...",
    "is_error": false
  }
]
```

## 4. Yanıt B: son cevap

```json
{
  "stop_reason": "end_turn",
  "content": "README 42 satır.",
  "tool_calls": [],
  "usage": { "input_tokens": 610, "output_tokens": 12 }
}
```

## Döngü kuralları

| Durum | Davranış |
|---|---|
| `stop_reason = end_turn` | Run `succeeded` |
| `stop_reason = tool_use` | Tool'ları çalıştır, sonuçları ekle, tekrar çağır |
| Maksimum adım veya token bütçesi aşıldı | Run `failed` |
| Bilinmeyen tool veya geçersiz argüman | Çalıştırma; `is_error: true` sonucu modele gönder |
| Tool hata verdi | `is_error: true` sonucu modele gönder |

## Event sırası (bu örnek)

1. `StepStarted` (1)
2. `LlmRequested`
3. `LlmResponded` (tool isteği)
4. `ToolRequested`
5. `ToolResulted`
6. `StepCompleted` (1)
7. `StepStarted` (2)
8. `LlmRequested`
9. `LlmResponded` (son cevap)
10. `StepCompleted` (2)
11. `RunSucceeded`
