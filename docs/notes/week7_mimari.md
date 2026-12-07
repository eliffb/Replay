# Hafta 7: Mimari (MCP adaptörü ve injection testleri)

Ayrıntı: [Rehber 18](rehber/18_mcp_injection.md). Karar:
[ADR-007](../adr/007-mcp-adapter.md). Sonuç tablosu: README "Prompt injection".

```
worker açılışı: mcp.yaml → tools/list → registry'ye "issues__get_issue" ...
çağrı:          handle_call → izin → claim → Tool.handler
                                              └─ sunucuyu başlat, tools/call, kapat
```

Motorun geri kalanı MCP'yi bilmiyor.

## Değişen dosyalar

| Dosya | Ne yapar? |
|---|---|
| `tools/mcp.py` **yeni** | Config, keşif, çağrı, hata sınıflandırma |
| `tools/untrusted.py` **yeni** | Tool çıktısını `<tool_output>` içine alır |
| `examples/issues_server.py`, `mcp.yaml` **yeni** | Sahte issue sunucusu |
| `mock_llm/scenarios/issues.yaml` **yeni** | Yerel + MCP tool kullanan run |
| `tools/policy.py` | Listesiz agent artık yalnız `none` riskli tool kullanır |
| `tools/redact.py` | Görünmez Unicode karakterleri siler |
| `tools/builtin.py` | Dosya yazma `sandbox/files/` içine; defterler dışarıda |
| `worker/agent_loop.py` | İstekte tool mesajlarını işaretler, sisteme not ekler |
| `worker/main.py` | `REPLAY_MCP_CONFIG` |

## Davranış değişiklikleri

- `fake_http_get` gibi `read` tool'ları artık `--tool` ile istenmeli.
- `sandbox_write_file` dosyaları `.sandbox/files/` altına yazıyor.
- Yeni bağımlılık: `mcp`.

## Hafta 6'dan kapanan açıklar

| Açık | Çözüm |
|---|---|
| `read` tool'ları listesiz çalışıyordu | Artık listeye yazılmalı |
| Dosya yazma ödeme defterini ezebiliyordu | Ayrı klasör |

## Journal sorusu: Injection'a karşı hangi katman gerçekten işe yaradı?

Taslak cevap: testlerde engellenenlerin çoğunu **kodun zorladığı** sınırlar
durdurdu (allow-list, onay, şema doğrulama, ayrı klasör). `<tool_output>`
işaretinin işe yarayıp yaramadığını ise ölçmedik: testler yalnız etiketin
taklit edilemediğini kontrol ediyor, bir modelin ona uyduğunu değil. Bunu
kendi cümlelerinle yeniden yaz.

## Kendin dene

```powershell
docker compose --profile core --profile queue --profile ai up -d --build   # yeni senaryo için
$env:REPLAY_MCP_CONFIG = "examples/mcp.yaml"

$id = uv run replay runs create "triage" --model issues `
        --tool issues__get_issue --tool echo --tool issues__add_comment
uv run replay worker --once
uv run replay runs show $id          # üç tool, hepsi SUCCEEDED
Get-Content .sandbox\comments.log    # idempotency key + yorum
```

Sonra `--tool issues__add_comment` olmadan: `ToolDenied`. `mcp.yaml`'da
`add_comment` satırını `add_comment: {}` yap (risk belirtilmemiş): run onay
bekler.

```powershell
uv run pytest tests/security -v      # 20 saldırı senaryosu
Remove-Item Env:REPLAY_MCP_CONFIG
```

## Testler

| Test | Ne kanıtlıyor? |
|---|---|
| `test_one_run_uses_local_and_mcp_tools` | Kabul kriteri: aynı run, aynı kayıt hattı |
| `test_mcp_tools_need_the_same_permission` | Aynı izin hattı |
| `test_a_server_dying_mid_call_is_not_called_unreachable` | Gönderildikten sonraki hata tekrar denenmez |
| `test_an_unreachable_server_means_nothing_happened` | Bağlanamama güvenle tekrar denenir |
| `test_a_late_answer_is_unknown_not_repeated` | Zaman aşımı → insana sor |
| `tests/security/` | 20 senaryo + README tablosunun gerçekle aynı olduğu |

Bir test boşluğu bozma denemesiyle bulundu: "gönderildi" bayrağı bozulduğunda
geç cevap testi yine geçiyordu (onu dış zaman aşımı yakalıyor). Sunucunun
çağrı ortasında öldüğü test bu yüzden eklendi.

## Bilinen sınırlar

- Injection'ın tam çözümü yok: izinli gönderme tool'u veri sızdırabilir.
- Testler gerçek bir modelle değil, her söyleneni yapan sahte modelle.
- MCP: yalnız stdio, çağrı başına yeni process (yavaş).
- Sunucu kapalıysa worker hiç açılmaz.
- Sunucunun şeması ve açıklaması modele gider.
- `<tool_output>` işareti modelden bir ricadır, garanti değil.
