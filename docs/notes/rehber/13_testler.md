# Rehber 13: Testler

270 test (biri yalnız `-m chaos` ile çalışan kill testi). Testleri bilmek, sistemin **neyi garanti ettiğini** bilmek demek.
Bir garantiyi anlatırken "hangi test kanıtlıyor?" diyebilmelisin.

## 1. Test piramidi

| Katman | Klasör | Neyi test eder? | Hız |
|---|---|---|---|
| Birim | `tests/unit/`, `tests/test_*.py` | fold kuralları, tool registry, LLM adapter çevirileri, logging, clock | ms |
| Property | `tests/property/` | fold'un her geçerli geçmiş için özellikleri | saniye |
| Entegrasyon | `tests/integration/` | Gerçek Postgres ve Redis ile store, worker, kuyruk | saniyeler |
| Çökme | `test_crash_resume.py`, `test_queue.py` | Gerçek process'leri gerçekten öldürmek | en yavaş |

## 2. Altyapı: `tests/integration/conftest.py`

| Fixture | Kapsam | Ne verir? |
|---|---|---|
| `database_url` | session | testcontainers ile gerçek `postgres:16`, migration'lar uygulanmış |
| `fresh_database_url` | test | Her test için **yeni, boş bir veritabanı** (`CREATE DATABASE test_<uuid>`) |
| `conn` | test | Bu veritabanına autocommit bağlantı |
| `run_id` | test | Ortak veritabanına elle eklenmiş pending run |
| `redis_server` / `redis_url` | session / test | Gerçek `redis:7`; her testte `FLUSHDB` |
| `mock_llm` | test | Mock sunucu **aynı process'te** (`httpx.ASGITransport`, ağ yok) |
| `make_worker` | test | Kendi bağlantılarıyla worker üreten fabrika; `FakeClock`, `snapshot_every=4` |

**Neden sahte (mock) veritabanı değil, gerçek Postgres?** Test ettiğimiz şey
tam olarak Postgres'in davranışı: `FOR UPDATE`, `ON CONFLICT`, trigger,
`SKIP LOCKED`, transaction. Sahte bir veritabanı bunları taklit edemez.

**Neden her teste yeni veritabanı?** Worker'lar "bulduğu her pending run'ı"
alır. Başka testin run'ları karışırsa sonuç rastgele olur. Container'ı bir kez
açıp her test için yeni veritabanı yaratmak hem izole hem hızlı.

## 3. Test teknikleri (her biri bir ders)

### Zamanı kontrol etmek

`FakeClock` + `clock.advance(TTL + 1 sn)`: lease'in bitmesi, sweeper'ın
"60 sn dokunulmamış" kuralı beklemeden test edilir. Sınırda dikkat: sweeper
testinde tam `GRACE` değil `GRACE + 1 sn` ilerletiliyor, çünkü koşul `<`
(eşitlik sınırı).

### Sahte bağımlılıklar (test double)

| Sahte | Dosya | Ne yapar? |
|---|---|---|
| `FrozenLLM` | `test_leases.py` | İlk çağrıda donar, `wake_up` ile uyanır: zombi |
| `CountingLLM` | `test_queue.py` | Çağrıları sayar: I8 |
| `MemorySink` | `agent_loop.py` | Event ve claim'leri bellekte tutar |
| `ScriptedLLM`, `ActTool`, `FlakyLLM` | `test_retry.py`, `test_reliability.py` | İstenen hataları üretir |
| Dinlenmeyen port | `redis://127.0.0.1:1` | "Redis kapalı": I7 |

Bunların hepsi `Protocol` sayesinde mümkün (Bölüm 01).

### Her noktadan devam

`test_resume_from_every_event`: Tam geçmişi üret, sonra 1, 2, 3... her
noktada kes ve oradan devam ettir. Her seferinde aynı sonuç. 4 senaryo ×
~15 kesme noktası.

### Gerçek çökme

`test_crash_at_named_point_then_restart`, 10 çökme noktasıyla parametrik:

```
1. Worker'ı alt process olarak REPLAY_CRASH_AT=<nokta> ile başlat
   → çıkış kodu 137, run 'running'
2. Yeni worker başlat → ölünün lease'i canlı, hiçbir şey yapmamalı
3. Lease'i bitir (expires_at = '-infinity')
4. Yeni worker başlat → run 'succeeded'
5. Event tipleri BEKLENEN listeyle birebir aynı; seq 1..13 boşluksuz
```

"Hiçbir şey eksik değil, hiçbir şey iki kez yazılmamış" iddiasının kanıtı.

`test_kill_during_a_slow_llm_call_then_restart`: Gerçek `process.kill()`,
LLM çağrısının ortasında.

`test_publisher_killed_after_sending_loses_nothing`: Publisher'ı
`after:XADD`'de öldürür; mesaj iki kez gider, hiç kaybolmaz.

### Eşzamanlılık

- `test_i1_fifty_parallel_writers_produce_gapless_seq`: 50 thread aynı run'a
  yazar, seq 1..50.
- `test_two_workers_on_one_run_execute_it_once`.
- `test_i3_zombie_worker_cannot_write_after_takeover` (Bölüm 09).

### Mutation testing (elle)

Testin işe yaradığını nasıl bilirsin? **Kodu bilerek boz**, testin kırıldığını
gör. Hafta 4'te yapılanlar:

| Bozulan | Kırılan testler |
|---|---|
| `leases.check` devre dışı | 3 fencing testi |
| `acquire`'daki `WHERE expires_at <= now` kaldırıldı | `test_only_one_holder...`, `test_two_workers...` |

İlginç sonuç: lease kontrolü kaldırılınca bile I8 testi geçti, çünkü fencing
çakışan worker'ları `LOST` yapıyordu. Bu **derinlemesine savunma**
(defense in depth): bir katman bozulunca diğeri tutuyor. Ama aynı zamanda
I8 testinin tek başına lease'i test etmediğini gösteriyor.

### Kararsız (flaky) test: `test_resume_from_every_event`

Hafta 12'de tam paket bir kez bu testte düştü, tek başına çalıştırınca geçti.
Neden: test, devam ettirilen geçmişi tam koşuyla **birebir** karşılaştırıyor;
ama `ToolResulted.duration_ms` gerçek saatle ölçülüyor ve makine yoğunken 0 ms
yerine 1 ms çıkabiliyor. Bu bir davranış değil bir **ölçüm** (`events.py`'de
"replay ignores it" yazıyor). Düzeltme: testte süreler karşılaştırmadan önce
sıfırlanıyor.

Düzeltmenin işe yaradığını göstermek için `perf_counter`'ı rastgele sapan bir
saatle değiştirdik: eski test 3 kez düştü, yeni test geçti. Kararsız bir testi
"bir daha çalıştırınca geçti" diye bırakma; nedenini bul ve onu **zorla**
tekrar üret.

## 4. Değişmez → test haritası

| Değişmez | Test |
|---|---|
| Event log değişmez | `test_i1_events_cannot_be_updated/deleted` |
| seq boşluksuz | `test_i1_fifty_parallel_writers...` |
| İmkânsız geçmiş reddedilir | `test_impossible_histories_are_rejected` |
| Tablolar event'lerle uyumlu | `test_worker_finishes_a_run_and_tables_match_events` |
| Snapshot = tam fold | `test_snapshot_plus_tail_equals_full_fold`, property testleri |
| Her yerden devam | `test_resume_from_every_event`, çökme testleri |
| I2: yan etki körlemesine tekrarlanmaz | `test_i2_hundred_kills...`, `test_t7_*`, `test_non_idempotent_tool_is_not_blindly_repeated` |
| Retry, DLQ, requeue | `test_t6_dead_after_the_budget_then_requeued`, `test_a_retry_waits_for_its_time` |
| Bozuk run kuyruğu tıkamaz | `test_unreadable_history_does_not_block_other_runs` |
| I6: bekleyen run restart'tan sağ çıkar | `test_i6_killed_while_asking_then_approved`, `test_i6_waiting_run_survives_restarts_and_resumes` |
| İzin ve onay | `test_policy_table`, `test_unlisted_tool_is_denied...`, `test_silence_means_no`, `test_only_one_answer_counts` |
| MCP aynı kayıt ve izin hattında | `test_one_run_uses_local_and_mcp_tools`, `test_mcp_tools_need_the_same_permission` |
| Ele geçirilmiş model ne yapabilir | `tests/security/` (20 senaryo) |
| Tek run tek trace; içerik sızmaz | `test_telemetry.py` |
| Chaos kontrolleri ihlali yakalar | `test_chaos_checks.py` |
| SDK, CLI, örnek agent | `test_sdk.py` |
| Panel kaçışlar ve sır gizler | `test_panel.py` |
| Slotlar yan yana çalışır, her run bir kez | `test_queue.py` |
| API bağlantıyı yeniden kullanır, kopanı yeniler | `test_api.py` |
| I4: ağsız playback aynı event'ler | `test_replay.py`, `tests/regression/` |
| I3 | `test_i3_zombie...`, `test_write_with_old_token_is_rejected` |
| I7 | `test_i7_redis_down_loses_nothing`, `test_publisher_killed_after_sending...` |
| I8 | `test_i8_same_message_three_times_runs_once` |
| README'deki her test adı ve bağlantı gerçek | `tests/test_readme_claims.py` |
| Konteyner yığını README'deki gibi çalışır, root değil | `deploy/smoke.sh` (pytest değil; CI'da ayrı adım) |

## 5. Çalıştırma

```powershell
uv run pytest                                   # hepsi (Docker açık olmalı)
uv run pytest tests/unit                        # hızlı, Docker'sız
uv run pytest -k i3 -v                          # adında i3 geçenler
uv run pytest -m chaos -s                       # 100 öldürme, ~3 dk
uv run pytest tests/integration/test_leases.py -x   # ilk hatada dur
uv run ruff check . ; uv run mypy src tests mock_llm examples
```

## Kendin yaz

1. Mutation alıştırması: aşağıdakileri **tek tek** yap, hangi testin
   kırıldığını tahmin et, çalıştır, geri al (`git checkout -- <dosya>`).
   - `append_event`'ten `FOR UPDATE`'i sil
   - `emit`'te `sink.append` ile `state = new_state` sırasını değiştir
   - `call_tool`'da `repeatable`'ı hep `True` yap
   - `publish_batch`'te `UPDATE`'i `send`'den önceye al
   - `_handle`'da `STOPPED` için de XACK yap
   Kırılmayan varsa: bu bir **test boşluğu**. Onu yakalayacak testi yaz.
2. `test_resume_from_every_event`'i kendi cümlelerinle anlat.

## Sorular

1. Neden mock veritabanı yerine testcontainers?
2. `fresh_database_url` olmasaydı hangi testler rastgele başarısız olurdu?
3. Çökme testleri neden alt process kullanıyor, aynı process'te `os._exit`
   çağıramaz mıydık?
4. Bir testin geçmesi kodun doğru olduğunu kanıtlar mı?

<details><summary>Cevaplar</summary>

1. Test edilen davranış Postgres'in kendisi (kilitler, `ON CONFLICT`,
   trigger, transaction). Sahte bir veritabanı bunları doğru taklit edemez;
   testler yanlış bir güven verir.
2. Worker kullanan testler: `find_runnable` diğer testlerin run'larını da
   bulurdu, sweeper başka run'ları duyururdu. Sonuçlar test sırasına bağlı olurdu.
3. `os._exit` pytest'in kendisini öldürürdü. Alt process ölür, test process'i
   yaşar ve sonucu kontrol eder.
4. Hayır. Sadece testin denediği durumlarda doğru olduğunu gösterir.
   Mutation testi bunu ölçmenin bir yolu: kodu bozduğunda kırılmayan bir test,
   o davranışı korumuyor demektir.

</details>
