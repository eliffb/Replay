# Rehber 06: Tool'lar

Model "şu tool'u şu argümanlarla çalıştır" der; bizim kodumuz çalıştırır.

## 1. `Tool` tanımı: `tools/registry.py`

```python
@dataclass(frozen=True, kw_only=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, object]      # JSON Schema
    handler: ToolHandler               # async (args, context) -> str
    # Varsayılan yok: tool ekleyen bu üçünü düşünmek zorunda.
    side_effect: SideEffect            # NONE / READ / WRITE / DESTRUCTIVE
    idempotent: bool
    reconcile: Reconcile | None        # async (args, context) -> sonuç ya da None
```

**En önemli tasarım kararı:** `side_effect`, `idempotent` ve `reconcile`
alanlarının **varsayılan değeri yok**. `kw_only=True` ile her alanı adıyla
vermek zorundasın. Yeni tool ekleyen kişi "bu tool iki kez çalışırsa ne olur?"
sorusunu atlayamaz.

| Kavram | Anlamı | Örnek |
|---|---|---|
| `idempotent` | İki kez çalışmak bir kez çalışmakla aynı sonucu verir | Dosyaya aynı içeriği yazmak: evet. E-posta göndermek: hayır |
| `side_effect` | Dış dünyaya etkisi | `echo`: NONE, HTTP GET: READ, dosya yazma: WRITE |
| `reconcile` | "Bu çağrı gerçekten oldu mu?" sorusunu cevaplar | `fake_payment` deftere bakar |

`context.idempotency_key` aynı çağrının her denemesinde aynıdır; gerçek bir
tool bunu dış servise iletir (Bölüm 16). `Tool.schema_version` parametre
şemasının hash'i; `tool_executions`'a yazılır.

Agent döngüsü `idempotent` ve `reconcile`'a bakarak, sonucu belirsiz kalan
bir çağrıda ne yapacağına karar veriyor (Bölüm 16).

## 2. `ToolRegistry`

| Metot | Ne yapar? |
|---|---|
| `register(tool)` | Aynı ad iki kez → hata. **Şemayı kayıt anında doğrular** (`check_schema`): bozuk şema run ortasında değil, açılışta patlar |
| `get(name)` | Yoksa `UnknownToolError` |
| `specs()` | Modele gönderilecek `ToolSpec` listesi |
| `validate(name, args)` | Argümanları JSON Schema'ya karşı kontrol, tüm hataları tek mesajda |
| `execute(name, args)` | Önce doğrula, sonra handler. **Handler geçersiz argüman görmez** |

Hata hiyerarşisi:

```
ToolError                 "mesajı modele gösterilebilir"
 ├── UnknownToolError
 ├── InvalidToolArgumentsError
 ├── ToolExecutionError
 └── RetryableToolError     "şimdi olmadı, yan etki yok, tekrar dene"
```

`ToolError` modele geri gönderilir (`is_error=True`), model düzeltip tekrar
deneyebilir. Beklenmeyen bir istisna (tool'da bug) ise loglanır; mesajda yalnız
"Tool X failed unexpectedly" yazar, iç detay sızdırılmaz. İdempotent olmayan
tool'da bu durum belirsiz sayılır (Bölüm 16).

Kimin hangi tool'u çağırabileceğine registry **karışmaz**: o karar
`tools/policy.py`'de (Hafta 6, [Bölüm 17](17_izin_onay.md)). `side_effect`
orada risk seviyesi olarak kullanılır. Tool sonuçları kaydedilmeden önce
`tools/redact.py`'den geçer.

Tool'ların hepsi yerel olmak zorunda değil: MCP sunucularının tool'ları da
aynı `Tool` kalıbıyla kaydedilir ([Bölüm 18](18_mcp_injection.md)).

## 3. Yerleşik tool'lar: `tools/builtin.py`

| Tool | Yan etki | İdempotent | Not |
|---|---|---|---|
| `echo` | NONE | evet | Metni geri verir |
| `fake_http_get` | READ | evet | Sözlükten sayfa; yoksa "404" `ToolExecutionError` |
| `sandbox_write_file` | WRITE | evet | Yalnız `sandbox/files/` içine yazar (defterlere ulaşamaz) |
| `fake_payment` | DESTRUCTIVE | **hayır** | `payments.log`'a satır; `reconcile` var |
| `fake_email` | WRITE | **hayır** | `emails.log`'a satır; `reconcile` yok |

### Sandbox güvenliği (path traversal)

Model `path="../../etc/passwd"` gönderebilir. Savunma:

```python
base = root.resolve()
target = (base / relative).resolve()     # ".." ve symlink'leri çözer
if target == base or not target.is_relative_to(base):
    raise ToolExecutionError("Path is outside the sandbox")
```

Önce `resolve()`, **sonra** kontrol. Ters sırada yapsaydık `a/../../x`
kontrolü geçerdi. Mutlak yol (`/etc/x`) verilirse `base / "/etc/x"` zaten
`/etc/x` olur ve kontrolden geçemez.

Dosya yazmak bloklayan bir işlem, bu yüzden `asyncio.to_thread` ile event
loop dışında çalışır (heartbeat'in neden önemsediğini Bölüm 10'da göreceksin).

`default_registry(sandbox_root, pages)` beş tool'u kaydeder. Worker
`REPLAY_SANDBOX` (varsayılan `.sandbox`) klasörünü verir.

## Kendin yaz

1. `ToolRegistry.execute` ve `validate`'i ezberden yaz.
2. Yeni bir tool yaz: `add` (iki sayıyı toplar). JSON Schema'sını yaz,
   `side_effect` ve `idempotent` değerlerine karar ver ve gerekçelendir.
3. Sandbox kontrolüne karşı 3 saldırı yolu dene: `..`, mutlak yol, boş yol.
   `tests/unit/test_tool_registry.py`'de hangileri test ediliyor?

## Sorular

1. `idempotent` alanına varsayılan `True` verseydik ne riske girerdik?
2. Şema neden `execute` sırasında değil `register` sırasında kontrol ediliyor?
3. Tool'daki beklenmeyen bir istisnanın mesajı neden modele gönderilmiyor?
4. `sandbox_write_file` neden idempotent sayıldı? Hangi durumda bu yanlış olur?

<details><summary>Cevaplar</summary>

1. Biri e-posta gönderen bir tool ekleyip alanı unutursa, çökme sonrası
   tool tekrar çalışır ve e-posta iki kez gider. Varsayılan olmadığı için
   unutmak mümkün değil.
2. Bozuk şema bir programcı hatasıdır, işlenen veriyle ilgili değil. En erken
   anda (worker açılırken) fark edilmeli, run'ların ortasında değil.
3. İç detaylar (dosya yolları, stack bilgisi, sırlar) modele, oradan da
   kullanıcıya sızabilir. Detay log'a gider.
4. Aynı yola aynı içeriği iki kez yazmak aynı son durumu verir. Ama arada
   başka biri dosyayı değiştirdiyse, tekrar yazmak onun değişikliğini ezer.
   Ya da "dosyaya ekle" (append) yapan bir tool olsaydı idempotent olmazdı.

</details>
