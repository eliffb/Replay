# Rehber 01: İskelet ve test edilebilirlik

Hiçbir özellik yazmadan önce kurduğun zemin. Buradaki kararlar sonraki her
dosyayı etkiliyor.

## 1. Proje dosyası: `pyproject.toml`

| Bölüm | Ne işe yarar? |
|---|---|
| `[project] dependencies` | Uygulamanın çalışması için gerekenler: fastapi, psycopg, pydantic, redis, typer... |
| `[project.scripts] replay = "replay.cli.main:app"` | `uv run replay ...` komutu buradan gelir |
| `[dependency-groups] dev` | Yalnız geliştirme: pytest, mypy, ruff, hypothesis, testcontainers |
| `[tool.ruff]` | Satır uzunluğu 88, seçili kurallar |
| `[tool.mypy] disallow_untyped_defs` | Tipsiz fonksiyon yazamazsın |
| `[tool.pytest.ini_options] asyncio_mode = "auto"` | `async def test_...` ek işaret olmadan çalışır |

**En ilginç satırlar:**

```toml
[tool.ruff.lint.flake8-tidy-imports.banned-api]
"datetime.datetime.now" = { msg = "Use Clock instead." }
"uuid.uuid4" = { msg = "Use IdGen instead." }
```

Bu, kuralı **makineye** yazdırmak demek. Birisi `datetime.now()` yazarsa CI
kırmızı olur. Yalnız `clock.py` ve `idgen.py` muaf (`per-file-ignores`).

`src/` düzeni: kod `src/replay/` altında. Böylece testler kurulu paketi
kullanır, "yanlışlıkla klasörden import" olmaz.

## 2. Zaman ve kimlik: `clock.py`, `idgen.py`

```python
class Clock(Protocol):
    def now(self) -> datetime: ...

class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

class FakeClock:
    def __init__(self, initial_time: datetime) -> None: ...
    def now(self) -> datetime: return self._current_time
    def advance(self, delta: timedelta) -> None: self._current_time += delta
```

**Neden?** Lease'in bitmesini test etmek için 30 saniye beklemek yerine
`clock.advance(timedelta(seconds=31))` dersin. I3 testi tam olarak böyle
çalışıyor.

**`Protocol` nedir?** "Şu metoda sahip her şey olur" diyen yapısal tip.
`SystemClock` `Clock`'tan miras almıyor ama `now()` metodu olduğu için mypy
onu `Clock` kabul ediyor (duck typing'in tip kontrollü hâli).

`IdGen` aynı fikir: `SystemIdGen` gerçek UUID, `FakeIdGen` `fake-id-1`,
`fake-id-2`... üretir.

**Kural:** Zaman ve rastgelelik dışarıdan **enjekte** edilir (dependency
injection). Bu projede `now` hep parametre olarak iner:
`record_event(..., now)`, `acquire(..., now, ttl)`.

## 3. Ayarlar: `config.py` ve `settings.py`

İki dosya var, çünkü tarihsel:

| Dosya | Davranış | Kim kullanıyor? |
|---|---|---|
| `config.py` (Hafta 0) | Sabitler, **import anında** okunur (Hafta 11'den beri varsayılanlı) | `main.py` (uygulama adı), `migrate.py` |
| `settings.py` (Hafta 3) | `env(name, default)`: yoksa geliştirme varsayılanı | Worker, CLI, publisher, API |

`settings.py` fonksiyon olarak yazıldı (`database_url()`), sabit değil. Neden?
Testler process başladıktan sonra ortam değişkenini değiştirip worker'ı
başlatıyor; değer **çağrı anında** okunmalı.

## 4. Loglama: `logging.py`

`JsonFormatter` her log kaydını tek satır JSON yapar:

```json
{"level": "INFO", "message": "Working on run ...", "logger": "replay.worker.runner"}
```

**Neden JSON?** İnsan değil makine okuyacak (log toplama, filtreleme). Hata
varsa `exception` alanına traceback eklenir.

Kodda her modül `logger = logging.getLogger(__name__)` ile kendi logger'ını
alır. `setup_logging()` yalnızca **giriş noktalarında** (CLI, worker main,
FastAPI) çağrılır, kütüphane kodunda asla.

## 5. Altyapı: `compose.yaml`

| Servis | Profil | Not |
|---|---|---|
| `postgres:16` | `core` | Kalıcı volume, healthcheck `pg_isready` |
| `redis:7` | `queue` | `--appendonly yes`: yeniden başlayınca mesajlar kalır |
| `mock-llm` | `ai` | Projenin `Dockerfile`'ından build edilir |

Profil: `docker compose --profile core up -d` yalnızca Postgres'i açar.
İhtiyacın kadarını çalıştırırsın.

**Hafta 12:** `Dockerfile` iki aşamalı ve root değil; bütün motoru tek komutla
açan ayrı bir dosya var (`docker-compose.prod.yml`, proje adı `replay-prod`).
İkisi de [Bölüm 23](23_docker_deploy_readme.md)'te. Bu dosyadaki `compose.yaml`
geliştirme içindir; ikisi aynı anda çalışabilir.

## 6. CI: `.github/workflows/ci.yml`

Her push'ta sırayla: `uv sync --locked` → `ruff check` → `mypy` → `pytest` →
`pytest -m chaos` → `docker build` → `deploy/smoke.sh` (konteyner yığınının
duman testi, Bölüm 23). `--locked`: `uv.lock` `pyproject.toml` ile uyuşmuyorsa
başarısız ol (biri bağımlılık ekleyip kilidi güncellemeyi unutmasın).

**Hafta 8:** aktif bir span varsa log satırına `trace_id` ve `span_id` eklenir
(`logging.py`); logdan trace'e geçebilirsin ([Bölüm 19](19_gozlemlenebilirlik.md)).

## Kendin yaz

1. Boş bir dosyaya `Clock` protokolünü, `SystemClock` ve `FakeClock`'u yaz.
2. `FakeClock` kullanan bir test yaz: zamanı 5 sn ilerlet, farkı doğrula.
3. `pyproject.toml`'da `uuid.uuid4`'ü yasaklayan satırı ezberden yaz.

## Sorular

1. Neden `datetime.now()` yasak? Yasak olmasaydı hangi test yazılamazdı?
2. `config.py` ile `settings.py` farkı ne? Worker neden `config.py` kullanmıyor?
   (API de artık `database_url()` okuyor; neden?)
3. `setup_logging()` neden kütüphane koduna konmaz?
4. `uv sync --locked` neyi yakalar?

<details><summary>Cevaplar</summary>

1. Kod kendi saatini okursa test zamanı kontrol edemez. Lease süresinin
   dolmasını veya sweeper'ın "60 sn dokunulmamış" kuralını test etmek için
   gerçekten beklemek gerekirdi. I3 zombi testi `FakeClock.advance` ile
   yazılıyor.
2. `config.py` değerleri import anında bir kez okur. `settings.py` her çağrıda
   yeniden okur. Testler (worker, API, SDK) farklı `DATABASE_URL` ile
   çalışıyor; sabit okunsaydı ilk import'taki değer kalırdı.
3. Loglamanın nasıl yapılacağına uygulama karar verir. Kütüphane global
   logger'ı değiştirirse uygulamanın ayarını ezer.
4. `pyproject.toml` değişmiş ama `uv.lock` güncellenmemişse CI durur. Her
   makinede aynı sürümler kurulur.

</details>
