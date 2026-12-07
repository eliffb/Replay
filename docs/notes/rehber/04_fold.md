# Rehber 04: Fold, geçmişten durum

`core/fold.py` projenin en önemli dosyası. Diğer her şey bunun etrafında.

## 1. Fikir

```
durum = başlangıç
her event için:
    durum = apply(durum, event)
```

Fonksiyonel programlamadaki `reduce`/`fold`. Aynı event listesi **her zaman**
aynı durumu verir. Bu yüzden `apply` **saf** (pure) olmalı:

- I/O yok (veritabanı, ağ, dosya)
- saat yok, rastgelelik yok
- girdiyi değiştirmez; yeni nesne döner

Bu sayede: çöken worker'ın durumu başka bir process'te birebir yeniden
kurulur; testler veritabanı olmadan çalışır; hypothesis binlerce geçmiş
deneyebilir.

## 2. `RunState`

```python
class RunState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")   # değiştirilemez

    run_id: str
    status: RunStatus = PENDING
    messages: tuple[Message, ...] = ()     # LLM'e gidecek konuşma
    total_tokens: int = 0
    output: str | None = None
    error_class: str | None = None

    # Şimdiki (veya son) adım
    step_no: int = 0
    step_open: bool = False
    request: LLMRequest | None = None      # bu adımın LLM isteği
    response: LLMResponse | None = None    # bu adımın LLM cevabı
    requested_calls: tuple[str, ...] = ()  # ToolRequested yazılmış çağrı id'leri
    resolved_calls: tuple[str, ...] = ()   # ToolResulted yazılmış çağrı id'leri
    attempts: int = 0                      # şimdiki eylemin başarısız denemeleri
    retry_at: datetime | None = None       # ne zaman tekrar denenecek
    approval: ApprovalState | None = None  # açık soru ya da son cevabı

    @property
    def pending_calls(self) -> list[ToolCall]:
        # cevaptaki tool çağrılarından sonucu henüz gelmemiş olanlar
```

**`frozen=True` ve `tuple`:** Liste değil tuple, çünkü değiştirilemez olmalı.
Güncelleme `state.model_copy(update={...})` ile yeni bir nesne üretir.

**Tasarım dersi:** `RunState`'te yalnızca **sıradaki eylemi seçmek** için
gereken bilgi var. Agent döngüsü (Bölüm 07) yalnız bu alanlara bakarak karar
veriyor.

## 3. `apply`: kurallar tablosu

| Event | Ön koşul (`_require`) | Durumda ne değişir? |
|---|---|---|
| (ilk event) | `RunCreated` olmalı | `messages = (user: prompt,)` |
| her event | `run_id` aynı olmalı | |
| `RunStarted` | status `pending` | status → `running` |
| `ApprovalDecided` | status `waiting_approval`; aynı çağrı; `mark_done` yalnız `unknown_outcome` | status → `running`, `approval.decision` |
| diğer hepsi | status `running` | |
| `RunFailed` | | status → `failed`, `error_class` |
| `RunSucceeded` | adım açık değil | status → `succeeded`, `output` |
| `StepStarted` | adım açık değil; `step_no == önceki+1` | adımı aç, `request/response/calls` sıfırla |
| `LlmRequested` | adım açık, doğru step_no, henüz istek yok | `request` |
| `LlmResponded` | istek var, cevap yok | `response`, `messages += assistant`, `total_tokens +=` |
| `ToolRequested` | çağrı bekleyen bir çağrı; daha önce istenmemiş | `requested_calls += id` |
| `ToolResulted` | çağrı istenmiş ve sonuçlanmamış | `resolved_calls += id`, `messages += tool` |
| `StepCompleted` | cevap var; bekleyen çağrı yok | adımı kapat |
| `RetryScheduled` | yarım LLM isteği ya da istenmiş tool; `attempt == attempts+1` | `attempts`, `retry_at` |
| `ToolDenied` | çağrı istenmiş ve sonuçlanmamış | `resolved_calls += id`, `messages +=` "Not allowed: ..." (hata) |
| `ApprovalRequested` | çağrı açık | status → `waiting_approval`, `approval` |
| `RunDead` | status `running` | status → `dead` |
| `RunRequeued` | status `dead` | status → `running`, sayaçlar sıfır |

`LlmResponded`, `ToolResulted`, `ToolDenied` ve `StepStarted` `attempts`/`retry_at`'i
sıfırlar. Son üçü `approval`'ı da temizler.

Kural ihlali → `InvalidEventError("StepCompleted: tool calls are unresolved")`.

**İki görevi var:**

1. **Okurken:** Veritabanındaki geçmişten durumu kurmak.
2. **Yazarken:** Yeni event'i yazmadan **önce** kontrol etmek. Agent döngüsü
   `apply(state, event)` çağırır; imkânsız bir event'se istisna atılır ve
   **veritabanına hiç yazılmaz**.

Yani `apply` hem "okuyucu" hem "bekçi".

### Mesaj geçmişi nasıl oluşuyor?

```
RunCreated(prompt="2+2?")       messages: [user "2+2?"]
LlmResponded(tool_call echo)    messages: [user, assistant(tool_calls=[echo])]
ToolResulted("4")               messages: [user, assistant, tool "4"]
LlmResponded("Cevap 4")         messages: [..., assistant "Cevap 4"]
```

Sonraki LLM isteği `messages` listesinin tamamını gönderir. Konuşma hafızası
event'lerden türetiliyor.

## 4. `fold`

```python
def fold(events, initial=None) -> RunState:
    state = initial
    for event in events:
        state = apply(state, event)
    if state is None:
        raise InvalidEventError("No events")
    return state
```

`initial` snapshot'tan gelebilir: "seq 10'daki durum bu, 11'den itibaren
uygula".

## 5. `STATE_VERSION`

```python
STATE_VERSION = 3   # RunState'in şekli değişince artır (Hafta 6'da 2 → 3)
```

Snapshot'lar `RunState`'in JSON hâli. `RunState`'e alan eklersen eski
snapshot'lar uyumsuz olur. Versiyonu artırırsın, `load_state` yalnız güncel
versiyondaki snapshot'ları okur; eskiler yok sayılır ve tüm event'ler fold
edilir. Snapshot **önbellek**: kaybolması sadece yavaşlatır.

## 6. Testleri

- `tests/unit/test_fold.py`: Her kural için "şu geçmiş reddedilir" örnekleri.
- `tests/property/test_fold_properties.py`: hypothesis **geçerli geçmişler
  üretir** (0–4 adım, adım başına 1–3 tool çağrısı, herhangi bir yerde kesilmiş)
  ve üç özelliği kontrol eder:
  - `fold(sonrası, initial=fold(öncesi)) == fold(hepsi)`: geçmişi
    herhangi bir yerden ikiye bölmek sonucu değiştirmez.
  - Aynısı, ara durum JSON'a çevrilip geri okunduğunda da geçerli. Yani
    snapshot kayıpsız.
  - Her adımda tutarlılık: `apply` önceki durumu değiştirmez (saflık);
    tool sonuçları istendikleri sırada gelir; `resolved_calls` her zaman
    `requested_calls`'un alt kümesidir; `succeeded` ise adım açık değildir.

**Property-based test nedir?** Tek bir örnek yerine "her geçerli girdi için
doğru olan kural" yazarsın; araç yüzlerce rastgele girdi dener. Hata bulursa
girdiyi **küçültür** (shrink) ve en basit örneği gösterir.

## Kendin yaz

1. `apply` fonksiyonunu boş dosyada yaz. Önce yalnız `RunCreated`,
   `RunStarted`, `StepStarted`, `StepCompleted`, `RunSucceeded`. Sonra LLM,
   sonra tool event'lerini ekle.
2. Kendi sürümünü `tests/unit/test_fold.py`'ye karşı çalıştır (import'u
   kendi modülüne çevirerek).
3. `pending_calls` özelliğini ezberden yaz.

## Sorular

1. `apply` saf olmasaydı ne bozulurdu?
2. `ToolRequested` için neden hem "bekleyen çağrı mı" hem "daha önce
   istenmemiş mi" kontrolü var?
3. `StepStarted` neden `request`, `response`, `requested_calls`,
   `resolved_calls` alanlarını sıfırlıyor?
4. `RunFailed`'ın neden "adım açık değil" ön koşulu yok, `RunSucceeded`'ın var?
5. `STATE_VERSION`'ı artırmayı unutursan ne olur?

<details><summary>Cevaplar</summary>

1. Aynı event'ler farklı makinede (veya farklı zamanda) farklı durum
   verebilirdi. Devam eden worker, ölen worker'ın gördüğü durumu göremezdi.
   Replay ve devam etme garantisi biterdi.
2. İlki "model böyle bir çağrı istedi mi?" diye sorar, uydurma id'yi reddeder.
   İkincisi aynı çağrının iki kez başlatılmasını engeller.
3. Bu alanlar yalnız **şimdiki** adımı tanımlar. Yeni adım temiz başlamalı,
   yoksa önceki adımın cevabı yeni adımın cevabı sanılırdı.
4. Başarısızlık her an olabilir (LLM hatası, bütçe, yarım tool). Başarı ise
   yalnız adım düzgün kapandıktan sonra gelir.
5. `RunState`'e eklenen alan eski snapshot'ta yoktur. `extra="forbid"` ve
   zorunlu alanlara bağlı olarak ya doğrulama hatası (o zaman fold'a geri
   düşülür) ya da daha kötüsü varsayılan değerle **yanlış** durum okunur.

</details>
