# Rehber 12: Dış kapılar, API ve CLI

Sistemin içine API'den girilir. CLI da (Hafta 11'den beri) SDK üzerinden aynı
API'yi kullanır; iş mantığı ikisinde de değil, `store` fonksiyonlarında.

## 1. HTTP API: `main.py` ve `routes.py`

```
GET  /healthz                 {"status": "ok"}
POST /runs                    201 {"id", "status": "pending"}
GET  /runs/{run_id}           run satırı, yoksa 404
GET  /runs/{run_id}/events    event listesi; run yoksa 404
GET  /runs, /runs/{id}/state, /approvals, /dlq        (Hafta 11)
POST /runs/{id}/requeue                               (Hafta 11)
GET  /panel ...               web paneli (Bölüm 22)
```

Çalıştırma: `uv run uvicorn replay.main:app --reload`, belgeler
`http://localhost:8000/docs` (FastAPI otomatik üretir).

### Doğrulama katmanda başlar

```python
class RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1)

class CreateRunRequest(BaseModel):
    agent_def: AgentConfig       # worker'ın kullandığı aynı model
    input: RunInput
```

Hatalı istek (prompt yok, bilinmeyen alan, `max_steps: 0`) FastAPI tarafından
**422** ile reddedilir, veritabanına ulaşmaz. `AgentConfig`'in yeniden
kullanılması önemli: API'nin kabul ettiği her tanım worker'ın da kabul
edeceği bir tanımdır.

`run_id: UUID` yol parametresi: UUID olmayan değer 422 alır.

### Onay endpoint'leri (Hafta 6)

| İstek | Cevap |
|---|---|
| `GET /runs/{id}/approvals` | Açık soru (yoksa boş liste), 404 |
| `POST /runs/{id}/approvals` `{tool_call_id, decision, decided_by, comment}` | 200, 404, 409 (bekleyen o soru değil / süresi geçmiş), 422 |

409 Conflict: istek biçimce doğru ama run'ın şu anki durumuna uymuyor.
**Kimlik doğrulama yok**: API'ye ulaşan herkes onaylayabilir; yalnız yerelde
kullan.

### Bilinen sadelikler (bilinçli)

- Bağlantılar havuzdan gelir (Hafta 10).
- Senkron `def` endpoint'ler: FastAPI bunları thread havuzunda çalıştırır,
  event loop bloklanmaz.
- İlk iki `GET` endpoint'i hâlâ doğrudan SQL yazıyor; yeniler `store`
  fonksiyonlarını kullanıyor. Birleştirilebilir.
- 500'de iç hata mesajı istemciye verilmez (`detail="Could not create run"`),
  sebep `from exc` ile zincirde kalır.

## 2. CLI: `cli/main.py` (typer)

```
replay db migrate
replay runs create "prompt" [--model single_tool] [--max-steps 10]
       [--tool AD]... [--no-approval] [--on-reject skip|fail]
replay runs list [--limit 20]
replay runs show <id>          durum, event'lerden fold edilerek
replay events <id>             geçmiş, satır satır
replay worker [--once]
replay publisher [--once]
replay dlq list | requeue <id>
replay approvals list
replay approvals approve|reject|done <id> [--by kim] [--comment ...]
```

`pyproject.toml`'daki `[project.scripts] replay = "replay.cli.main:app"`
sayesinde `uv run replay` çalışır. `typer`, fonksiyon imzasından argümanları
üretir: `prompt: str` → zorunlu argüman, `typer.Option(...)` → bayrak.
Alt gruplar `app.add_typer(runs_app, name="runs")` ile.

Dikkat edilecekler:

- `runs show` durumu `runs.status`'tan değil `GET /runs/{id}/state` ile,
  yani event'lerden okur. Gerçeğin kaynağını gösterir.
- `events` çıktısında `request` alanı gizlenir (`exclude`), çünkü her
  `LlmRequested` tüm konuşmayı içerir ve ekranı doldurur.
- Hatalar kullanıcıya traceback olarak değil, `err=True` ile stderr'e kısa
  mesaj ve çıkış kodu 1 olarak verilir.
- `worker` ve `publisher` komutları `worker/main.py` ve `queue/publisher.py`'deki
  fonksiyonları çağırır. Aynı kod `python -m replay.worker.main` ile de
  çalışır (çökme testleri bunu kullanır).

**Hafta 8:** API, worker, publisher ve CLI'ın `create` / `approve` komutları
başlarken `setup_telemetry` çağırır; endpoint ayarlı değilse hiçbir şey olmaz
([Bölüm 19](19_gozlemlenebilirlik.md)).

**Hafta 9:** `replay playback`, `rerun`, `to-test` ve `runs create
--agent-file` ([Bölüm 20](20_replay.md)).

**Hafta 10:** API bağlantıyı her istekte açmaz, havuzdan alır
(`routes.connection()`); `replay worker --concurrency N`
([Bölüm 21](21_performans.md)).

**Hafta 11:** `REPLAY_API_URL` verilirse CLI o API'ye gider; yoksa API'yi kendi
process'inde çalıştırır ([Bölüm 22](22_chaos_sdk_panel.md)).

## Kendin yaz

1. `replay runs cancel <id>` komutunu tasarla (yazma, sadece tasarla): hangi
   event? `fold.apply` neye izin vermeli? Çalışan worker bunu nasıl fark eder?
   (İpucu: `ApprovalDecided` gibi, dışarıdan yazılan bir event.)
2. `curl` ile `POST /runs` isteği at, sonra `replay events` ile aynı run'ı
   CLI'dan gör.

## Sorular

1. API neden `AgentConfig`'i kendi modeliyle değil worker'ın modeliyle
   doğruluyor?
2. `runs show` neden `runs.status` yerine fold kullanıyor?
3. `async def` endpoint içinde senkron psycopg kullansaydık ne olurdu?

<details><summary>Cevaplar</summary>

1. Tek bir doğruluk tanımı olsun diye. Ayrı model olsaydı API'nin kabul edip
   worker'ın reddettiği run'lar oluşabilirdi (`InvalidRunDefinition`).
2. Event'ler gerçeğin kaynağı. Ayrıca fold geçmişin okunabildiğini de kanıtlar;
   bozuk geçmiş burada hemen görünür.
3. Event loop bloklanırdı: bir sorgu sürerken sunucu diğer istekleri
   karşılayamazdı. Senkron `def` ile FastAPI işi thread havuzuna verir.

</details>
