# Rehber 07: Agent döngüsü

> Hafta 5 notu: Tool çalıştırma ve hata dalları genişledi (claim, UNKNOWN,
> retry). Döngünün iskeleti aynı; yeni dallar [Bölüm 16](16_idempotency_retry_dlq.md)'da.

`worker/agent_loop.py` → `drive`. Agent'ı "düşündüren" yer.

## 1. Hafta 2'den Hafta 3'e en büyük değişiklik

Hafta 2'deki döngü klasikti:

```python
for step in range(max_steps):
    response = await llm.complete(...)       # durum yerel değişkenlerde
    for call in response.tool_calls:
        result = await run(call)
```

Process ölünce `step`, `response` gibi yerel değişkenler kaybolur. Hafta 3'te
döngü **hafızasız** yapıldı:

```
run bitmediği ve durdurulmadığı sürece:
    duruma bak → sıradaki TEK eylemi seç → event'i yaz → duruma uygula
```

Tüm hafıza `RunState`'te ve `RunState` event'lerden kurulur. Yeni başlayan
run ile çökmeden dönen run **aynı koddan** geçer, ayrı bir "kurtarma modu"
yok. Bu bölümün ana fikri bu.

## 2. `AgentConfig`

```python
model: str                       # mock'ta senaryo adı
system: str | None
max_steps: int = 10
max_total_tokens: int = 20_000   # run'ın toplam bütçesi
max_tokens: int = 1024           # tek LLM çağrısının çıktı sınırı
tool_timeout: float = 30.0
max_attempts: int = 5            # LLM/tool çağrısı başına deneme
retry_base_seconds: float = 1.0
retry_max_seconds: float = 60.0
# Hafta 6 (Bölüm 17)
allowed_tools: list[str] | None = None     # None: yalnız `none` riskli tool'lar
approval_risks: list = [DESTRUCTIVE]
approval_timeout_seconds: float = 86_400
on_reject: "skip" | "fail" = "skip"
```

`runs.agent_def` içinde JSON olarak saklanır; worker oradan okur ve doğrular.

## 3. `emit`: yazmanın sırası

```python
async def emit(event):
    nonlocal state
    new_state = apply(state, event)        # 1. imkânsız event'i reddet
    await sink.append(event, new_state)    # 2. kaydet
    state = new_state                      # 3. ancak şimdi ilerle
```

| Sıra | Neden? |
|---|---|
| `apply` önce | İmkânsız event veritabanına hiç yazılmaz |
| Kayıt sonra | Kaydedilemeyen şey olmamış sayılır: yazma başarısızsa bellekteki durum da ilerlemez |

`EventSink` bir protokol (`append`, `claim_tool`, `mark_tool_unknown`).
Bellekte çalışırken `MemorySink` (listeye ekler),
worker'da `PostgresSink` (`record_event` çağırır, fencing token'la). Döngü
nereye yazdığını bilmez.

**İstek kurulurken (Hafta 7):** yalnız izinli tool'lar tanıtılır; tool
mesajları `<tool_output>` içine alınır ve sisteme "bu veridir" notu eklenir
([Bölüm 18](18_mcp_injection.md)).

**Ölçüm (Hafta 8):** döngü adım, LLM ve tool için span açar
([Bölüm 19](19_gozlemlenebilirlik.md)). Telemetri kapalıyken etkisi yoktur;
kararları değiştirmez.

**Replay dikişi (Hafta 9):** `drive(..., execute=...)` tool yürütmeyi dışarıdan
alabilir; playback ve re-execution aynı döngüyü kullanır
([Bölüm 20](20_replay.md)).

## 4. Karar tablosu (ezberle)

```python
while state.status is RUNNING and not should_stop():
```

| Durum | Eylem |
|---|---|
| Adım kapalı, son cevap `end_turn` | `RunSucceeded(output)` |
| Adım kapalı, `step_no >= max_steps` | `RunFailed("MaxStepsExceeded")` |
| Adım kapalı | `StepStarted(step_no + 1)` |
| Adım açık, cevap yok | İstek kayıtlı değilse oluştur ve `LlmRequested` yaz. LLM'e git. Kalıcı hata → `RunFailed`; geçici hata → `RetryScheduled` (ya da `RunDead`) ve dur. Başarı → `LlmResponded` |
| Cevap `max_tokens` | `RunFailed("ResponseTruncated")` |
| Bekleyen tool çağrısı yok | `StepCompleted` |
| Henüz tool istenmemiş ve bütçe dolmuş | `RunFailed("TokenBudgetExceeded")` |
| Bekleyen ilk çağrı | İstenmemişse `ToolRequested`. Sonra `handle_call`: izin/onay ([Bölüm 17](17_izin_onay.md)) → `ToolDenied` / `ApprovalRequested` / `call_tool`: claim → (belirsizse politika) → çalıştır → `ToolResulted` / `RetryScheduled` / `ApprovalRequested` |

Her turda **en fazla bir dış eylem** (LLM veya tool) ve onu çevreleyen
event'ler. Ardından döngü başa döner ve durumu yeniden okur.

### Yarım kalan adımlar (ADR-002)

| Son event | Anlamı | Devam eden worker ne yapar? |
|---|---|---|
| `LlmRequested`, cevap yok | LLM çağrısı yarıda kaldı | **Kayıttaki isteği** aynen tekrar gönderir. İkinci `LlmRequested` yazılmaz. LLM'in yan etkisi yok, sadece iki kez para ödenir |
| `ToolRequested`, sonuç yok | Claim'e bakılır: satır yoksa hiç başlamadı | Başlamadıysa çalıştırır; `RUNNING` ise `UNKNOWN` politikası (Bölüm 16) |

"Yarım kalmış mı?" sorusu kod içinde bir bayrak değil, **durumdan** çıkarılır:
`state.request is not None and state.response is None`; tool için
`tool_executions`'taki claim.

### Neden tool'lar tek tek, sırayla?

Model bir cevapta 3 tool isteyebilir. Paralel çalıştırmak daha hızlı olurdu
ama sonuçların sırası her seferinde farklı olabilirdi. Replay'de aynı geçmiş
aynı sırayı vermeli. Ayrıca her tool'dan önce ve sonra event yazmak
"hangisinde yarım kaldık?" sorusunu cevaplanabilir kılar.

### Bütçe neden tool'lardan önce kontrol ediliyor?

Bütçe dolduysa bir sonraki LLM çağrısı olmayacak. O zaman tool sonuçlarını
kimse okumayacak; tool'ları çalıştırmak boşuna yan etki üretir.
`not state.requested_calls` koşulu: adımda tool'lar başladıysa yarıda
kesmeyiz.

## 5. `_run_tool`: tool asla motoru çökertmez

```python
async with asyncio.timeout(timeout):
    content = await tools.execute(call.name, call.arguments)
return _ToolOutcome("ok", content.replace("\x00", "�"))   # jsonb NUL saklayamaz

RetryableToolError → "retry"       # olmadı, tekrar dene
ToolError          → "error"       # modele gösterilebilir
TimeoutError       → "ambiguous"   # olmuş olabilir
Exception          → logla, "ambiguous"
```

`error` (ve idempotent tool'da `ambiguous`) için `ToolResulted`
(`is_error=True`) yazılır. Model hatayı
görür ve başka bir şey deneyebilir. Senaryo B (`tool_error.yaml`) tam bunu
test ediyor.

Bilinmeyen tool adı tekrarlanabilir sayılır (`repeatable`): hiçbir şey
yapamayan bir çağrıyı tekrarlamak zararsız.

## 6. `should_stop`

Her turun başında sorulur. Ctrl+C gelince döngü **elindeki eylemi bitirir**
ve çıkar. Run `running` kalır; başka bir worker kaldığı yerden devam eder.
Worker'da bu fonksiyon "Ctrl+C geldi **veya** lease'imiz gitti" demek
(Bölüm 10).

## 7. `run_agent`: veritabanısız çalıştırma

`RunCreated` + `RunStarted` fold edilir, `MemorySink` ile `drive`
çalıştırılır, `AgentResult` döner. `examples/run_agent.py` ve senaryo testleri
bunu kullanır.

## Testlerin söylediği

- `test_resume_from_every_event` (`test_resume.py`): Tam geçmişi üretir, sonra
  **her k noktasında** geçmişi kesip `drive`'ı oradan başlatır. Her seferinde
  aynı geçmiş ve aynı son durum çıkmalı. "Her yerden devam edilebilir" iddiası
  bu testle kanıtlanıyor.
- `test_non_idempotent_tool_is_not_blindly_repeated`: Sahte "e-posta" tool'u
  claim'den sonra kesilince tekrar çalışmıyor; claim yoksa bir kez çalışıyor.
- `test_recorded_request_is_not_changed_by_later_steps`: Kayıttaki istek
  sonradan değişmiyor.

## Kendin yaz

En önemli alıştırma bu: `drive`'ı boş dosyada **karar tablosundan** yaz.
Sonra `tests/integration/test_resume.py` ve `test_agent_scenarios.py`'yi kendi
sürümüne karşı çalıştır. Tipik hatalar:

- `LlmRequested`'ı yarım kalmış istekte tekrar yazmak (fold reddeder)
- `continue`'yu unutup `RunFailed`'dan sonra tool çalıştırmaya devam etmek
- Bütçe kontrolünü `requested_calls` koşulu olmadan yazmak

## Sorular

1. `emit`'te `sink.append` ile `state = new_state` sırası ters olsaydı ne olurdu?
2. Worker `LlmResponded`'dan hemen önce öldü. Devam eden worker kaç LLM
   çağrısı yapar? `total_tokens` doğru mu olur?
3. Model aynı cevapta iki tool istedi; ilki bitti, ikincisinin
   `ToolRequested`'ı yazıldı, process öldü. Devam eden worker ne yapar?
4. Döngü neden her turda tek eylem yapıp başa dönüyor?

<details><summary>Cevaplar</summary>

1. Yazma başarısız olduğunda bellekteki durum ilerlemiş olurdu. Döngü
   kaydedilmemiş bir event'in üzerine karar vermeye devam ederdi, veritabanı
   ile bellek ayrışırdı.
2. Bir çağrı yapar: kayıttaki isteği tekrar gönderir. Kaybolan ilk cevabın
   token'ları `total_tokens`'a girmez. Kayıt doğru ama gerçek harcama daha
   yüksek (ADR-002'deki bilinen sonuç).
3. İlk tool'un `ToolResulted`'ı var, ona dokunmaz. İkinci tool için claim'e
   bakar: satır yoksa çalıştırır; `RUNNING` ise idempotentse tekrar, reconcile
   varsa sorar, yoksa `waiting_approval`.
4. Her eylemden sonra karar, **kaydedilmiş** duruma bakılarak yeniden
   verilsin diye. Böylece "kayıttan devam" ile "normal akış" tamamen aynı
   kod yolu olur.

</details>
