# Rehber 03: Event'ler ve durum makinesi

## 1. Durum makinesi: `state_machine.py`

```python
class RunStatus(StrEnum):
    PENDING, RUNNING, WAITING_APPROVAL, SUCCEEDED, FAILED, DEAD
```

```
pending ──▶ running ──▶ succeeded
               │  ▲
               │  └──── waiting_approval   (onay ya da belirsiz tool)
               ├──▶ failed
               └──▶ dead                   (DLQ; requeue ile running'e döner)
```

`ALLOWED_TRANSITIONS` sözlüğü her durumdan nereye gidilebileceğini söyler.
`succeeded` ve `failed`'ın hedefi **boş küme**: bitmiş run bir daha
değişmez. `dead` yalnız açık bir requeue ile `running`'e dönebilir.

`transition(current, target)`: izin yoksa `ValueError`. Tek bir yerde
kontrol, her yerde aynı kural.

**`StrEnum` neden?** `RunStatus.PENDING == "pending"` doğrudur. Veritabanına
`.value` ile yazarız, okurken `RunStatus("pending")` ile çeviririz.

`WAITING_APPROVAL` ve `DEAD` Hafta 5'te kullanılmaya başladı (Bölüm 16).

## 2. Event'ler: `events.py`

Her event bir pydantic modeli:

```python
class EventBase(BaseModel):
    model_config = ConfigDict(extra="forbid")   # bilinmeyen alan = hata
    event_type: str
    schema_version: int = Field(default=1, ge=1)

class StepStarted(EventBase):
    event_type: Literal["StepStarted"] = "StepStarted"
    run_id: str
    step_no: int = Field(ge=1)
```

### 16 event, bir run'ın dili

| Event | Ne zaman? | Önemli alanlar |
|---|---|---|
| `RunCreated` | Run oluşturuldu | `input` (`{"prompt": ...}`) |
| `RunStarted` | Bir worker ilk kez aldı | |
| `StepStarted` | Yeni adım | `step_no` |
| `LlmRequested` | LLM'e gidilecek | `request` (tam istek!) |
| `LlmResponded` | Cevap geldi | `response` |
| `ToolRequested` | Model tool istedi | `tool_name`, `tool_call_id`, `arguments` (sırlar gizli), `tool_version` |
| `ToolResulted` | Tool bitti | `result`, `is_error` |
| `StepCompleted` | Adımın tüm tool'ları bitti | |
| `RunSucceeded` | Model son cevabı verdi | `output` |
| `RunFailed` | Run başarısız | `error_class`, `error_message` |
| `RetryScheduled` | Geçici hata, sonra denenecek | `target`, `attempt`, `retry_at` |
| `ApprovalRequested` | İnsan karar vermeli | `kind`, `tool_call_id`, `arguments`, `risk`, `reason`, `expires_at` |
| `ApprovalDecided` | İnsan (ya da süre) cevapladı | `decision`, `decided_by`, `comment` |
| `ToolDenied` | Çağrı çalışmayacak | `reason`, `decided_by` |
| `RunDead` | Vazgeçildi, DLQ'da | `error_class` |
| `RunRequeued` | DLQ'dan geri alındı | |

**İsimlendirme:** Event'ler **geçmiş zaman** (Created, Requested, Resulted).
Event "şu oldu" demektir, "şunu yap" (command) değil.

**Requested / Responded çiftleri neden ayrı?** Dış dünyaya dokunmadan
**önce** niyeti kaydetmek için. Çökme sonrası "istek var, cevap yok" görürsen
dış çağrının yarıda kaldığını bilirsin (ADR-002). Tek event olsaydı yarım
kalan çağrıdan haberin olmazdı.

**`LlmRequested` neden isteğin tamamını saklıyor?** Çökme sonrası **aynı**
isteği gönderebilmek için. Arada tool listesi veya ayar değişmiş olsa bile
kayıttaki istek kullanılır. Bedeli: her istek tüm mesaj geçmişini içerdiği
için depolama adım sayısının karesiyle büyür (ADR-003, Hafta 10'da
ölçülecek).

### Discriminated union

```python
AnyEvent = Annotated[
    RunCreated | RunStarted | ... | RunFailed,
    Field(discriminator="event_type"),
]
_EVENT_ADAPTER = TypeAdapter(AnyEvent)

def parse_event(payload) -> AnyEvent:
    return _EVENT_ADAPTER.validate_python(payload)
```

Veritabanından `{"event_type": "StepStarted", "run_id": ..., "step_no": 2}`
gelir. Pydantic `event_type` alanına bakar ve **doğrudan** `StepStarted`
sınıfını seçer. 16 sınıfı tek tek denemez; hata mesajı da net olur.

Yazarken: `event.model_dump(mode="json")` → jsonb. Okurken:
`parse_event(payload)` → doğru sınıf. Gidiş-dönüş kayıpsız.

`Literal["StepStarted"]` + varsayılan değer: `StepStarted(run_id=..., step_no=1)`
yazarken tipi tekrar söylemene gerek yok, ama yanlış tipte bir dict geldiğinde
reddedilir.

**Hafta 9:** bazı event'lere replay için alanlar eklendi (istek hash'i, tool
riski, hata sınıfı, süre). Hepsinin varsayılanı var; eski satırlar okunur
([Bölüm 20](20_replay.md)).

## Kendin yaz

1. `ToolResulted` sınıfını ezberden yaz (alanlar ve varsayılanları).
2. Python REPL'de dene:
   ```python
   from replay.events import parse_event
   parse_event({"event_type": "StepStarted", "run_id": "r", "step_no": 0})
   ```
   Neden hata? (`ge=1`) Bir de `"extra": 1` alanı ekle; neden hata?
3. `ALLOWED_TRANSITIONS`'ı ezberden yaz.

## Sorular

1. Event'ler neden geçmiş zamanla adlandırılır?
2. `LlmRequested` olmasaydı, çökme sonrası LLM çağrısının yarım kaldığını
   nasıl anlardık?
3. `extra="forbid"` olmasaydı hangi tür hata sessizce geçerdi?
4. Bitmiş bir run'a yeni event gelirse kim reddeder?

<details><summary>Cevaplar</summary>

1. Event olmuş bir gerçeği kaydeder, değiştirilemez. "Yap" diyen bir komut
   reddedilebilir, ama olmuş bir şey reddedilemez.
2. Anlayamazdık. Son event `StepStarted` olurdu ve LLM'e hiç gidilmediğini mi
   yoksa gidilip cevabın kaybolduğunu mu bilemezdik. Kayıttaki isteği yeniden
   gönderemezdik.
3. Alan adındaki bir yazım hatası (ör. `stepno`) görmezden gelinir ve
   varsayılan değer kullanılırdı. Bozuk veri fark edilmeden saklanırdı.
4. `fold.apply`: `succeeded`/`failed` run için her event'te "run is not
   running" der (tek istisna: `dead` run'a `RunRequeued`). Ayrıca `transition()` bitmiş durumdan geçişe izin vermez.

</details>
