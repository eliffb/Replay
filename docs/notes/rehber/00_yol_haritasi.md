# Rehber 00: Yol haritası

Bu rehber, projeyi **sen yazmışsın gibi** bilmen için. Haftalık notlar
(`week*_kavramlar.md`, `week*_mimari.md`) "ne yaptık" sorusunu cevaplıyor. Bu
rehber ise "sıfırdan yazsaydım hangi sırayla, neyi neden yazardım?" sorusunu.

**Kapsam:** Hafta 11 sonu. Projeye eklenen her şeyle birlikte
bu rehber de güncellenir: değişen dosyanın bölümü düzeltilir, yeni bir katman
gelirse yeni numaralı bölüm açılır ve aşağıdaki tabloya eklenir.

## Nasıl çalışmalısın?

Her bölümü şu döngüyle çalış:

1. Bölümü oku. Kod parçalarını açık dosyayla yan yana oku.
2. **Kendin yaz** kısmındaki alıştırmayı kodun dosyasına **bakmadan** yap
   (boş bir dosyada, ya da kâğıtta).
3. Kendi yazdığını gerçek dosyayla karşılaştır. Fark nerede, neden?
4. **Sorular**ı cevapla, sonra `<details>` içindeki cevaba bak.

Bir bölümü "bitti" saymanın ölçüsü: o katmanı birine tahtada çizip
anlatabilmek ve testlerinden birini bozup neden bozulduğunu söyleyebilmek.

## Bölümler (yazılış sırasıyla)

| # | Bölüm | Dosyalar | Hafta |
|---|---|---|---|
| 01 | [İskelet ve test edilebilirlik](01_iskelet.md) | `pyproject.toml`, `clock.py`, `idgen.py`, `logging.py`, `settings.py`, compose, CI | 0 |
| 02 | [Veritabanı ve event log](02_veritabani.md) | `migrations/`, `migrate.py`, `store/events.py` | 1 |
| 03 | [Event'ler ve durum makinesi](03_eventler.md) | `events.py`, `state_machine.py` | 1–3 |
| 04 | [Fold: geçmişten durum](04_fold.md) | `core/fold.py` | 3 |
| 05 | [LLM katmanı](05_llm.md) | `llm/`, `mock_llm/` | 2 |
| 06 | [Tool'lar](06_toollar.md) | `tools/` | 2 |
| 07 | [Agent döngüsü](07_agent_dongusu.md) | `worker/agent_loop.py` | 2–3 |
| 08 | [Kalıcı run deposu](08_run_deposu.md) | `store/runs.py` | 3–4 |
| 09 | [Lease ve fencing](09_lease.md) | `store/leases.py` | 4 |
| 10 | [Worker](10_worker.md) | `worker/runner.py`, `worker/main.py`, `faults.py` | 3–4 |
| 11 | [Kuyruk: outbox, publisher, Redis](11_kuyruk.md) | `store/outbox.py`, `queue/` | 4 |
| 12 | [Dış kapılar: API ve CLI](12_api_cli.md) | `main.py`, `routes.py`, `cli/main.py` | 1–4 |
| 13 | [Testler](13_testler.md) | `tests/` | hepsi |
| 14 | [Final sınavı](14_final.md) | hepsi | |
| 15 | [Çalıştırarak öğren (lab)](15_calistirarak_ogren.md) | çalışan sistem | 4–5 |
| 16 | [Idempotency, UNKNOWN, retry, DLQ](16_idempotency_retry_dlq.md) | `store/tool_executions.py`, `retry.py`, `llm/ratelimit.py` | 5 |
| 17 | [İzin ve insan onayı](17_izin_onay.md) | `tools/policy.py`, `tools/redact.py`, `store/approvals.py` | 6 |
| 18 | [MCP adaptörü ve prompt injection](18_mcp_injection.md) | `tools/mcp.py`, `tools/untrusted.py`, `tests/security/` | 7 |
| 19 | [Gözlemlenebilirlik](19_gozlemlenebilirlik.md) | `obs/`, `store/health.py`, `observability/` | 8 |
| 20 | [Playback, re-execution, regresyon](20_replay.md) | `replay/`, `hashing.py` | 9 |
| 21 | [Yük testi ve eşzamanlılık](21_performans.md) | `loadtests/`, slotlar, API havuzu | 10 |
| 22 | [Chaos testi, SDK, panel](22_chaos_sdk_panel.md) | `chaos/`, `sdk/`, `panel/`, `examples/issue_triage/` | 11 |
| 23 | [Paketleme, compose, duman testi, README](23_docker_deploy_readme.md) | `Dockerfile`, `docker-compose.prod.yml`, `deploy/`, `README.md`, `tests/test_readme_claims.py` | 12 |
| 24 | [Sağlayıcı adaptörleri ve gerçek model düzeltmeleri](24_saglayici_adaptorleri.md) | `llm/factory.py`, `llm/openai_compat.py`, `llm/anthropic.py`, `llm/check.py`, `obs/setup.py` | 13 |
| 25 | [Gerçek sunucuya kurulum](25_sunucu_kurulumu.md) | `deploy/VPS.md`, `deploy/backup.sh`, `deploy/pull-backups.sh`, `auth.py`, `uptime.yml` | 13 |

Yazılış sırasıyla okuyacaksan 16–25'ü 11'den sonra oku.

## Tek cümlede proje

Bir AI agent'ın her adımını **önce kaydeden**, sonra yapan; böylece process
nerede ölürse ölsün başka bir process'in kayıttan **kaldığı yerden**
sürdürebildiği bir motor.

## Bir run'ın hayatı (bunu ezbere bilmelisin)

```
1. replay runs create "merhaba"
   └─ create_run: TEK transaction
        runs satırı (pending) + events[1]=RunCreated + outbox satırı

2. replay publisher
   └─ publish_batch: outbox'tan oku → XADD replay:runs → published_at yaz

3. replay worker  (serve)
   └─ XREADGROUP ile mesajı al: "run X'e bak"
   └─ work_on(X):
        acquire lease (token=1) ─ alamazsan BUSY
        heartbeat başlat (10 sn'de bir renew)
        start_run: load_state (snapshot + fold); pending ise RunStarted yaz
        drive: döngü
            duruma bak → bir eylem seç → event'i yaz (token kontrolüyle) → uygula
            StepStarted, LlmRequested, [LLM'e git], LlmResponded,
            ToolRequested, izin kontrolü, claim, [tool'u çalıştır], ToolResulted, StepCompleted, ...
            RunSucceeded
        release lease
   └─ XACK

4. replay events X   → 13 event (single_tool senaryosu)
```

Çökme olursa:

| Nerede ölür? | Ne olur? |
|---|---|
| `create_run` ortasında | Transaction geri alınır, hiçbir şey yok |
| Publisher XADD'den sonra | Mesaj bir daha gönderilir (tekrar zararsız, I8) |
| Worker run ortasında | Lease 30 sn'de biter, mesaj 60 sn sonra `XAUTOCLAIM` ile başkasına geçer, o da event'lerden devam eder |
| Redis mesajı kaybeder | Sweeper 60 sn sonra run'ı yeniden duyurur |
| Worker donup geri gelir (zombi) | Yazmaya çalışınca fencing token reddeder (I3) |
| Tool yan etkisinden sonra ölür | Sonuç `UNKNOWN`: idempotentse tekrar, reconcile varsa sor, yoksa insana sor (I2) |
| LLM 429/500 verir | `RetryScheduled`: backoff sonrası tekrar; 5 denemede `dead` |
| Onay beklerken worker'lar ölür | Hiçbir şey kaybolmaz: soru event'te; cevap gelince biri devam eder (I6) |

## Projenin üç altın kuralı

1. **Event log gerçeğin kaynağıdır.** `runs.status`, `steps` ve snapshot
   türetilmiş veridir; event'lerden yeniden hesaplanabilir.
2. **Önce kaydet, sonra devam et.** Kaydedilmemiş şey olmamış sayılır. Bu
   yüzden çökme her zaman "son kayıttan devam" demektir.
3. **Zaman ve şans dışarıdan gelir.** Kod asla `datetime.now()` veya
   `uuid4()` çağırmaz; `Clock` ve `IdGen` alır. Testler bu sayede zamanı
   ileri sarabilir.

## Değişmezler (invariant) listesi

Kodu okurken "bu satır hangi değişmezi koruyor?" diye sor.

| | Kural | Nerede korunuyor? |
|---|---|---|
| Event log yalnızca ekleme | Event silinmez, değişmez | Trigger, `0002_events_append_only.sql` |
| seq boşluksuz ve sıralı | Her run'da 1, 2, 3... | `append_event` + `FOR UPDATE` |
| İmkânsız geçmiş yazılmaz | Ör. cevapsız `StepCompleted` | `fold.apply` |
| I2 | Yan etki körlemesine tekrarlanmaz | `tool_executions.claim` |
| I3 | Eski worker yazamaz | `leases.check` |
| I6 | Onay bekleyen run restart'tan sağ çıkar | `ApprovalRequested` / `ApprovalDecided` event'leri |
| İzinsiz tool çalışmaz | Karar tek yerde | `policy.evaluate` |
| Playback = kayıt | Aynı döngü, her event karşılaştırılır | `replay/playback.py` |
| MCP de aynı hattan geçer | Adaptör sıradan bir `Tool` üretir | `tools/mcp.py` |
| I7 | Mesaj kaybolmaz | outbox + sweeper |
| I8 | Aynı mesaj, tek etki | lease + event log |
