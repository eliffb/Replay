# Hafta 6: Mimari (izin ve insan onayı)

Ayrıntılı anlatım: [Rehber 17](rehber/17_izin_onay.md). Karar:
[ADR-006](../adr/006-tool-lifecycle-and-unknown.md). Saldırı tablosu:
[threat-model.md](../threat-model.md).

## Akış

```
model: "fake_payment çağır"
  └─ ToolRequested (argümanlar gizlenmiş)
  └─ policy.evaluate
       deny             → ToolDenied → model hatayı görür, devam
       allow            → claim → çalıştır → ToolResulted
       require_approval → ApprovalRequested → run waiting_approval, worker serbest
                            ⋮  (dakikalar, günler; worker'lar ölebilir)
                          replay approvals approve / reject
                          ApprovalDecided + outbox  (tek transaction)
                          bir worker devam eder
```

## Değişen dosyalar

| Dosya | Ne yapar? |
|---|---|
| `tools/policy.py` **yeni** | Saf izin kararı |
| `tools/redact.py` **yeni** | Sır gizleme, sonuç kesme |
| `store/approvals.py` **yeni** | Açık sorular tablosu |
| `migrations/0006_approvals.sql` **yeni** | `approvals` |
| `events.py` | `ToolDenied`, `ApprovalDecided`; `ApprovalRequested` zenginleşti |
| `core/fold.py` | `ApprovalState`, `STATE_VERSION = 3` |
| `worker/agent_loop.py` | `handle_call`: önce izin, sonra çalıştırma |
| `store/runs.py` | `decide_approval`, `expire_approvals` |
| `queue/publisher.py` | Süresi geçen soruları reddeder |
| `cli/main.py`, `routes.py` | `replay approvals`, `/runs/{id}/approvals` |

## Davranış değişikliği (dikkat)

`allowed_tools` vermeyen bir run artık `write`/`destructive` tool
kullanamaz. Hafta 5'te oluşturduğun ödeme/e-posta run'ları da: onay versen
bile politika reddeder (`done` yine çalışır).

## Journal sorusu: Hangi tool'u onaya bağladım ve neden?

Varsayılan: riski `destructive` olanlar, yani `fake_payment`. Para geri
alınamaz ve yanlış tutar doğrudan zarardır. `fake_email` (`write`) listeye
eklenince onaysız gider; gerçek bir sistemde dışarıya giden e-posta için de
onay isterdim (`approval_risks: ["write", "destructive"]`). Bu soruyu kendi
cümlelerinle yeniden cevapla.

## Kendin dene

```powershell
docker compose --profile core --profile queue --profile ai up -d --build
uv run replay db migrate          # 0006
```

**Onayla:**

```powershell
$id = uv run replay runs create "odeme" --model payment --tool fake_payment
uv run replay worker --once
uv run replay runs show $id        # waiting_approval
uv run replay approvals list
uv run replay approvals approve $id --by elif --comment "tamam"
uv run replay worker --once
uv run replay events $id           # ApprovalRequested, ApprovalDecided, ToolResulted
```

**Reddet:** aynısı, `approvals reject $id`. `events`'te `ToolDenied`, defterde
satır yok. Dikkat: mock model reddedilse de "ödeme yapıldı" der, çünkü
senaryosu sabit. Gerçeği model cevabından değil event'lerden oku.

**İzinsiz:** `--tool` vermeden oluştur: `ToolDenied`, `decided_by: policy`.

**Onaysız çalıştır:** `--tool fake_payment --no-approval`.

## Testler

| Test | Ne kanıtlıyor? |
|---|---|
| `test_i6_killed_while_asking_then_approved` | Process gerçekten öldürülür (sorudan önce / sonra), onay sonrası tam 1 ödeme |
| `test_i6_waiting_run_survives_restarts_and_resumes` | Bekleyen run'ı hiçbir mekanizma kendiliğinden başlatmaz |
| `test_silence_means_no` | Süre dolunca reddedilir, geç "evet" kabul edilmez |
| `test_only_one_answer_counts` | İkinci cevap ve yanlış çağrı reddedilir |
| `test_answering_through_the_api` | 200 / 404 / 409 / 422 |
| `tests/unit/test_policy.py` | İzin tablosu, redaction |
| `tests/unit/test_approvals.py` | Döngü: onay, ret, izinsiz, belirsiz sonuç |

180 test (biri `-m chaos`). Kill testi izinlerle yeniden çalıştırıldı: 100
öldürme, çift yan etki yok.

## Bilinen sınırlar

- API'de kimlik doğrulama yok: yalnız yerelde.
- `LlmRequested`/`LlmResponded` gizlenmiyor; `replay events` çıktısında model
  cevabındaki argümanlar açık görünür.
- Alan adı eşleşmesi fazla gizleyebilir (adında `token` geçen her alan).
- ~~`read` tool'ları listesiz çalışır~~ ve ~~dosya yazma ödeme defterini
  ezebilir~~: Hafta 7'de kapandı ([week7_mimari.md](week7_mimari.md)).
- Süre dolması publisher çalışıyorsa işler.
- Worker soruyu sorup lease'i bırakmadan cevap verirsen devamı ~60 sn gecikir.
- `approvals approve <run>` o an açık olan soruyu cevaplar; önce `list`.
