# Hafta 9: Mimari (playback, re-execution, regresyon)

Ayrıntı: [Rehber 20](rehber/20_replay.md). Karar:
[ADR-009](../adr/009-replay-modes.md) (plan ADR-008 diyor; o numara geçen hafta
gözlemlenebilirliğe gitti).

```
events + agent_def = Recording ──┬─ playback ────> aynı event'ler mi?
                                 ├─ reexecute ───> diff + skorlar
                                 └─ to-test ─────> case_*.json + test_case_*.py
```

## Değişen dosyalar

| Dosya | Ne yapar? |
|---|---|
| `replay/recording.py` **yeni** | Kaydı yükler, dosyaya yazar, sırları siler |
| `replay/playback.py` **yeni** | Mod 1 |
| `replay/reexecute.py` **yeni** | Mod 2 |
| `replay/tools.py` **yeni** | Kayıttan tool tanımları (kodsuz) |
| `replay/diff.py`, `scorers.py` **yeni** | Fark ve puanlama |
| `replay/to_test.py`, `testing.py` **yeni** | Test üretimi |
| `hashing.py` **yeni** | Kanonik hash |
| `events.py` | Hash'ler, provider, tool riski, hata sınıfı, süre |
| `worker/agent_loop.py` | Tool yürütücüsü değiştirilebilir (`execute`) |
| `cli/main.py` | `playback`, `rerun`, `to-test`, `--agent-file` |
| `mock_llm/` | `variants` (prompt'a göre davranış), `triage`, `testing.py` |

## Davranış değişikliği

**Bu haftadan önce oluşturduğun run'lar tekrar oynatılamaz:** event'lerinde
gerekli alanlar yok, komut bunu söyleyip durur.

## Kendin dene

```powershell
docker compose --profile core --profile ai up -d --build    # triage senaryosu
$id = uv run replay runs create "Uygulama kaydedince cokuyor" `
        --agent-file examples/agents/triage.yaml
uv run replay worker --once

uv run replay playback $id          # Identical: 13 events
uv run replay rerun $id             # Same behaviour.
uv run replay rerun $id --system "Answer at once, without reading the issue."
uv run replay to-test $id --agent-file examples/agents/triage.yaml
uv run pytest tests/regression      # gecer
```

`tests/regression/` altında yeni bir dosya çifti oluşur (repodaki örneğin
yanına). Sonra [triage.yaml](../../examples/agents/triage.yaml) içindeki
`system` satırını `"Answer at once, without reading the issue."` yap ve testi
tekrar çalıştır: `behaves` kırılır, `plays_back` geçer. Satırı geri al.

**Ağsız playback:** `to-test`'in yazdığı `.json` ile Docker kapalıyken
`uv run replay playback tests/regression/case_a18e0456.json`.

**Live:** `uv run replay rerun $id --live` yeni bir run kuyruğa koyar; yazan
tool'lar onay bekler.

## Testler (`tests/integration/test_replay.py`)

| Test | Ne kanıtlıyor? |
|---|---|
| `test_i4_playback_is_identical_without_network` | I4: soketler kapalı, 8 senaryo |
| `test_model_failures_play_back`, `test_tool_failures_play_back` | Retry, DLQ, UNKNOWN yolları |
| `test_playback_is_strict` | Değişen sonuç, agent, eksik event → hata |
| `test_a_new_prompt_shows_where_behaviour_changes` | Diff |
| `test_reexecution_runs_no_tool` | İkinci ödeme yok |
| `test_the_generated_test_catches_a_regression` | Üretilen test gerçekten kırılıyor |
| `test_a_fixture_holds_no_recognisable_secret` | Dosyaya sır yazılmıyor |

Yazarken bir test sızıntı yakaladı: fixture'daki beklenen çıktı temizlenmemiş
kayıttan alınıyordu.

## Journal sorusu: Hangi koşulda replay'in "aynı" olduğunu iddia edebilirim?

Taslak cevap: **aynı kayıt + aynı agent tanımı + olay yazımını değiştirmemiş
motor** ile, süre ölçümü dışında her event eşit çıkıyorsa. İddia motorun bu
geçmişe aynı tepkiyi verdiğidir; modelin bugün aynı cevabı vereceği ya da
dünyada aynı şeyin olacağı değil. Kendi cümlelerinle yeniden yaz.

## Bilinen sınırlar

- Playback, run'ın kaç worker'a bölündüğünü yeniden üretmez (event'lerde yok).
- Motorun yazdığı biçim değişirse eski fixture'lar kırılır; yeniden üretilir.
- Re-execution ilk yeni çağrıda durur.
- Üretilen test mock model kullanır; gerçek model için istemciyi değiştirmelisin.
- Gerçek modelle tam eşleşme kırılgandır; `expect`'i düzenle.
- Sır temizleme tanıdığı biçimleri yakalar; fixture'ı commit'ten önce oku.
