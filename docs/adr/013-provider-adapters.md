# ADR-013: One adapter per model provider, chosen by a factory

## Status
Accepted (week 13).

## Context
The engine was written against a neutral request and response type, but only
Gemini and a mock were implemented, and the choice was an if/else inside the
worker. A first run with a real key also showed gaps: a bad key was reported as
a bad request, a retired model as a generic 400, `runs show` hid the error
message, a missing telemetry collector made the worker noisy and slow to stop,
and the request timeout was fixed.

## Decision
- **Adapters translate, the engine does not change.** `GeminiClient`,
  `OpenAIClient` (Chat Completions; also Ollama, vLLM and other compatible
  servers via `OPENAI_BASE_URL`) and `AnthropicClient` (Messages API) each map
  `LLMRequest` to the provider's wire format and back. Anything only that
  provider needs to see again (Gemini's `thoughtSignature`) travels in the
  opaque `provider_metadata`.
- **`factory.build_client`** reads `LLM_PROVIDER` and the keys from the
  environment. An unknown provider or a bad `REPLAY_LLM_TIMEOUT` stops the
  worker at start with a message, not on the first run.
- **Errors keep one vocabulary.** 401/403 are `LLMAuthError`; 404 is
  `LLMNotFoundError` (a kind of bad request: not retried); Gemini's 400 for an
  invalid key is turned into `LLMAuthError`.
- **`replay llm check <model>`** sends one tiny request. A model list is not
  proof that a model works for this account; a request is.
- **The failure message is part of the run state** (`error_message`, cleared when
  a dead run is requeued) and `runs show` prints it.
- **Telemetry is probed.** The worker opens a connection to the collector first;
  if nothing listens it logs one warning and runs without telemetry. Exports
  time out after 5 s unless configured otherwise.

## Consequences
- Adding a provider means one adapter and one line in the factory.
- The OpenAI-compatible and Anthropic adapters were written from the providers'
  documentation and are unit-tested against that format only. A real call may
  reveal differences; this is stated in the README.
- API keys are now in the worker's environment. They are never written to the
  event log, but anyone who can read the worker's environment can read them.
