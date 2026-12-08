# Rehber 20: Playback, re-execution, regresyon

`replay/` paketi, `hashing.py`. Kavramlar:
[week9_kavramlar.md](../week9_kavramlar.md).

## 1. Kayıt nedir?

Yeni bir tablo yok: `runs.agent_def` + `events`. Alternatif ayrı bir
`recordings` tablosuydu; iki kopya birbirinden ayrışabilirdi.

Eksik olanlar event'lere eklendi (hepsinin varsayılanı var, eski satırlar hâlâ
okunur):

- `LlmRequested`: `request_hash`, `provider`, `agent_hash`, `prompt_hash`
- `ToolRequested`: `side_effect`, `idempotent`, `reconcilable`
- `ToolResulted`: `error_class`, `duration_ms`

`agent_hash` varsayılanda kalan ayarları saymaz: yarın yeni bir ayar eklemek
eski sürümlerin hash'ini değiştirmesin.

## 2. Döngüdeki tek dikiş: `execute`

```python
ToolExecutor = Callable[[ToolRegistry, ToolCall, ToolContext, float],
                        Awaitable[ToolOutcome]]
run_tool = execute or _run_tool
```

`drive` zaten LLM'i, sink'i ve retry politikasını dışarıdan alıyordu. Tool
yürütme de eklenince replay motoru **kopyalamadan** aynı döngüyü kullanıyor.

## 3. Playback: `playback.py`

`_Tape` = kayıt + "neredeyim". Aynı zamanda döngünün sink'i:

```
drive bir event üretir → tape.append → sıradaki kayıtlı event'e eşit mi?
                                          evet: ilerle   hayır: DivergenceError
```

| Döngü ne ister? | Kayıttan ne verilir? |
|---|---|
| LLM cevabı | Sıradaki `LlmResponded`; hata kaydıysa aynı sınıftan exception |
| Tool sonucu | Sıradaki `ToolResulted` / retry / onay sorusundan çıkarılır |
| Claim | Hep `run` (yalnız `ReconcileFailed` için `unknown`) |
| `retry_at`, `expires_at` | Kayıttaki değer |

Döngünün yazmadığı event'ler (`RunStarted`, `ApprovalDecided`, `RunRequeued`,
motor hataları) dışarıdan gelmiştir: doğrudan `apply` edilir.

Kayıt yarıda bitiyorsa (çökme anı) `_EndOfRecording` ile sessizce durulur.

## 4. Re-execution: `reexecute.py`

Sink gerçek `MemorySink`, LLM gerçek (ya da mock), tool'lar kayıttan. Sonuç
**tool adı + argüman** ile aranır, çünkü yeni model farklı çağrı id'si üretir.

- Kayıtta yok → `UnrecordedCall`, dur. `_run_tool` hiç çağrılmaz.
- Onay sorusu → hiçbir şey çalışmayacağı için "evet"; o gün reddedilmişse "hayır".

## 5. Diff ve skorlar

`behaviour(events)` her run'ı satırlara çevirir:

```
call echo {"text":"..."}
result ...
answer label: bug
end succeeded
```

İlk farklı satır sapma noktasıdır; gerisini `difflib` hizalar. Skorlar
`Expect` modelindeki dolu alanlardan çalışır.

## 6. `to-test`

İki dosya: `case_<id>.json` (temizlenmiş kayıt + `expect`) ve küçük bir
`test_case_<id>.py`. İki test:

1. `plays_back`: motor değişti mi?
2. `behaves`: **güncel** agent hâlâ bekleneni yapıyor mu? "Güncel" için
   `agent_file` okunur; yoksa kayıttaki tanım kullanılır.

Başarısız bir run'dan üretilirse beklenti "başarılı olmalı"dır: test, hata
düzelene kadar kırmızı kalır.

`scrub` sırları siler ve hash'leri yeniden hesaplar; yoksa temizlenen kayıt
playback'te "bu istek kayıtta yok" derdi.

## Kendin yaz

1. `canonical_hash`'i bakmadan yaz. `sort_keys`'i kaldır; hangi test kırılır?
2. `_NOT_COMPARED` kümesinden `duration_ms`'i çıkarsan playback neden *bazen*
   kalır bazen geçer?
3. `tools/untrusted.py` içinde `<tool_output>` işaretini değiştir ve
   `uv run pytest tests/regression` çalıştır. Hangi test kırılıyor, ne diyor?
   Geri al.
4. `scorers.py`'ye "çıktı en fazla N karakter" skorlayıcısı ekle.

## Sorular

1. Playback'te `fake_payment` kayıtlıysa para neden gitmez?
2. Re-execution'da yeni sürüm aynı tool'u farklı argümanla çağırırsa?
3. Fixture'daki `expect` neden elle düzenlenebilir?
4. `ToolRequested`'a `side_effect` eklemeseydik hangi senaryo bozulurdu?

<details><summary>Cevaplar</summary>

1. Kayıttan kurulan tool'un kodu yok; döngü ona hiç ulaşmıyor, sonuç banttan.
2. Kayıtta yok: re-execution durur ve hangi çağrı olduğunu söyler.
3. Kayıt "ne oldu"yu tutar; test ise "ne olmalı"yı. Hatalı bir run'da ikisi
   farklıdır.
4. Onay gerektiren akışlar: risk bilinmeden politika `ApprovalRequested`
   üretemez ve playback sapar.

</details>
