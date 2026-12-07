# Rehber 17: İzin ve insan onayı

`tools/policy.py`, `tools/redact.py`, `store/approvals.py`; ayrıca döngüde
`handle_call` ve depoda `decide_approval`.

## 1. Problem

Model "ödeme yap" dedi. Yapmalı mıyız? Modelin isteği **güvenilmeyen
girdidir**: okuduğu bir metin onu yönlendirmiş olabilir. İki soru ayrı:

1. Bu agent bu tool'u kullanabilir mi? (politika, anında)
2. Bu çağrı için bir insan "evet" demeli mi? (onay, saatler sürebilir)

## 2. Politika: `tools/policy.py`

```python
def evaluate(allowed_tools, approval_risks, tool_name, risk) -> Verdict:
    if risk is None:                      # böyle bir tool yok
        DENY
    if allowed_tools is not None:
        if tool_name not in allowed_tools:
            DENY
    elif risk != NONE:                    # liste yok: dışarıya dokunmayanlar
        DENY
    if risk in approval_risks:
        REQUIRE_APPROVAL
    ALLOW
```

| `allowed_tools` | Risk | Sonuç (`approval_risks=[destructive]`) |
|---|---|---|
| yok | none | izin |
| yok | read / write / destructive | ret |
| tool listede | none / read / write | izin |
| tool listede | destructive | onay |
| tool listede değil | hepsi | ret |

**Neden saf fonksiyon?** Veritabanı, saat, ağ yok: tablo testiyle her durumu
denersin. **Neden argümanlara bakmıyor?** Planda `evaluate(agent, tool, args)`
yazıyor; henüz "tutar 100'den büyükse" gibi bir kuralımız yok, kullanılmayan
parametre eklemedik.

Alternatif: kontrolü tool'un içine koymak. Reddettik: kurallar dağılır, yeni
tool kontrolü unutabilir.

`read` neden listesiz değil (Hafta 7'de değişti)? Bir HTTP GET'in URL'si de
veri taşır: `?d=gizli`.

## 3. Döngüde: `judge` ve `handle_call`

Politika iki yerde kullanılır:

- LLM isteğini kurarken: reddedilecek tool'lar modele **hiç tanıtılmaz**.
- Her çağrıda: model yine de isteyebilir (uydurabilir), o yüzden asıl kontrol
  burada.

```
handle_call(call):
    cevap var ve "reject"    → on_reject fail ise RunFailed("ApprovalRejected"),
                               değilse ToolDenied
    cevap var ve "mark_done" → ToolResulted (insanın yorumu sonuç olur)
    politika DENY            → ToolDenied(decided_by="policy")
    politika ONAY, cevap yok → argümanlar geçerliyse ApprovalRequested, DUR
    call_tool(call)          → Hafta 5: claim, çalıştır, kaydet
```

Geçersiz argümanlı çağrı için insan rahatsız edilmez: `call_tool` onu zaten
"Invalid arguments" hatasıyla modele döndürür.

## 4. Beklemek: durum event'lerde

```
ApprovalRequested  → status waiting_approval, state.approval = (çağrı, tür)
                     worker: Outcome.WAITING, lease bırakılır, XACK
ApprovalDecided    → status running, state.approval.decision = ...
```

Bellekte bekleyen hiçbir şey yok. Bu yüzden **I6**: bütün worker'lar ölse de
soru durur, cevap gelince herhangi bir worker devam eder. `find_runnable` ve
sweeper yalnız `pending`/`running` baktığı için bekleyen run'ı kimse
dürtmez.

`ApprovalState` neden `RunState`'te? Onayladıktan sonra worker tool'u
çalıştırmadan ölürse, yeni worker "bu çağrı onaylanmıştı" bilgisini fold'dan
okur ve tekrar sormaz. Sonuç yazılınca (`ToolResulted`/`ToolDenied`) alan
temizlenir; sonraki çağrı kendi onayını ister.

## 5. Cevap vermek: `decide_approval`

Tek transaction:

```
SELECT status FROM runs ... FOR UPDATE     # iki cevap yarışamaz
waiting_approval mi? sorulan çağrı bu mu? süresi geçmiş mi?
ApprovalDecided yaz (record_event)
    → approvals satırını kapat
    → unknown_outcome onayıysa: tool_executions satırı PENDING (bir deneme daha)
    → outbox: run'ı uyandır
```

Cevap ve uyandırma mesajı birlikte yazılır (outbox, Bölüm 11): "onaylandı ama
kimse haberdar değil" durumu olamaz.

`approvals` tablosu event'lerden türetilmiş bir **görünümdür**: "açık sorular
neler, hangisinin süresi doldu?" sorgusu için. `approvals_open` unique
index'i bir run'ın aynı anda tek soru sormasını veritabanında garanti eder.

### Süre dolması

`publisher.sweep_once` → `expire_approvals`: süresi geçen sorular
`reject`, `decided_by="timeout"`. Sessizlik izin değildir.

## 6. Üç cevap

| Cevap | `permission` sorusunda | `unknown_outcome` sorusunda |
|---|---|---|
| `approve` | Çalıştır | Bir kez daha dene (risk senin) |
| `reject` | Çalıştırma | Tekrar çalıştırma; önceden olup olmadığı bilinmiyor |
| `mark_done` (`done`) | **geçersiz** (hiç başlamadı) | Zaten olmuş, sonuç olarak kaydet |

Geçersiz birleşimi `fold.apply` reddeder; yani log'a hiç giremez.

## 7. Kayıtlarda gizlilik: `tools/redact.py`

- `redact_arguments`: iç içe sözlük/liste gezer; adı sır gibi olan alanın
  değeri `[redacted]`, metin içindeki anahtar biçimleri de.
- `clean_result`: NUL karakterini değiştirir (jsonb saklayamaz), sırları
  gizler, 20 000 karakterde keser.

**İnce nokta:** gizlenen kopya **kayda** gider; tool gerçek argümanı alır
(döngü onu `LlmResponded`'daki cevaptan okur). Bu yüzden model cevabı event'i
gizlenmez: gizleseydik çökmeden sonra tool `[redacted]` ile çağrılırdı.

## Kendin yaz

1. `evaluate`'i yukarıdaki tabloya bakarak yaz, sonra
   `tests/unit/test_policy.py` ile dene.
2. `handle_call`'ın karar sırasını kâğıda yaz. "reject" kontrolü politikadan
   sonra olsaydı ne değişirdi?
3. Bozma deneyi: `decide_approval`'daki süre kontrolünü sil. Hangi test
   kırılır? (Beklenen: `test_silence_means_no`.) Sildiğin satırları editörde
   geri al (Ctrl+Z).
4. Tasarla: "100'den büyük ödeme onay ister" kuralı için `evaluate` nasıl
   değişir?

## Sorular

1. Reddedilen çağrı neden `ToolResulted` değil `ToolDenied`?
2. Onaylandıktan sonra ödeme yapılırken worker ölürse insana tekrar sorulur mu?
3. Aynı durumda e-posta için?
4. İki kişi aynı anda biri onay biri ret gönderirse?
5. Reddedilecek tool modele tanıtılmıyorsa çağrı anında kontrol gerekli mi?

<details><summary>Cevaplar</summary>

1. Log'dan "hiç çalışmadı, çünkü kim, neden" okunabilsin. `ToolResulted`
   tool'un çalıştığını söyler.
2. Hayır. Onay `state.approval`'da; claim `RUNNING` bulunur, `fake_payment`'ın
   `reconcile`'ı sorulur. Gerekirse onaylı olarak çalışır.
3. Evet, ama başka bir soru: `unknown_outcome`. İlk onay "gönder" izniydi;
   "bir daha gönder" izni değil.
4. `FOR UPDATE` sıraya sokar. İlki durumu `running` yapar, ikincisi
   `ApprovalError` (API'de 409) alır.
5. Evet. Model listede olmayan adı yine yazabilir. Listeyi daraltmak yalnız
   boşa deneme azaltır; güvenlik sınırı çağrı anındaki kontroldür.

</details>
