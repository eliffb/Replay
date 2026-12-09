# Rehber 23: Paketleme, compose, duman testi, README

`Dockerfile`, `docker-compose.prod.yml`, `deploy/smoke.sh`, `README.md`,
`tests/test_readme_claims.py`, `docs/adr/012-…`. Kavramlar:
[week12_kavramlar.md](../week12_kavramlar.md).

## 1. `Dockerfile`: iki aşama

```dockerfile
FROM python:3.12-slim AS build
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project     # bağımlılıklar (önbellekli katman)
COPY src ./src  ...
RUN uv sync --locked --no-dev                          # projenin kendisi

FROM python:3.12-slim
RUN useradd --system --uid 10001 ... && mkdir /sandbox && chown replay /sandbox
COPY --from=build /app /app
USER replay
HEALTHCHECK ... /healthz
CMD ["uvicorn", "replay.main:app", ...]
```

**Neden `--no-install-project` ile önce, sonra tam kurulum?** Bağımlılık
katmanı yalnız `uv.lock` değişince yeniden oluşur; kodu değiştirmek onu
bozmaz.

**Neden yollar aynı (`/app`)?** Proje yerinde kurulu (editable) ve
`migrate.py` migration klasörünü `parents[2] / "migrations"` ile bulur. Wheel
olarak kurulsaydı bu yol site-packages içine düşer, `replay db migrate` hiçbir
şey bulamazdı.

**Neden `/sandbox`?** Tool'ların yazdığı tek yer; `REPLAY_SANDBOX=/sandbox`
imajda varsayılan. Kök dosya sistemi salt okunur olduğu için başka yere
yazılamaz.

## 2. `docker-compose.prod.yml`

```yaml
x-app: &app          # her uygulama servisinin ortak ayarları
  read_only: true
  cap_drop: [ALL]
  healthcheck: { disable: true }     # imajın kontrolü yalnız API için
  depends_on:
    migrate: { condition: service_completed_successfully }
    redis:   { condition: service_healthy }
```

| Servis | Not |
|---|---|
| `postgres`, `redis` | Yayınlanmaz; yalnız ağ içinde. Veri hacimleri adlandırılmış |
| `migrate` | Bir kez çalışır (`restart: "no"`), başarısızsa hiçbir şey başlamaz |
| `api` | Yalnız `127.0.0.1`'e açılır; imajın healthcheck'i burada açık |
| `publisher`, `worker` (×2) | `restart: unless-stopped`: supervisor |
| `mock-llm` | Senaryolar imajın içinde |

Şifre: `${POSTGRES_PASSWORD:?mesaj}`. Boşsa compose `up`'ı reddeder; varsayılan
parola olmaz.

`name: replay-prod`: **zorunlu.** Compose proje adını klasörden alır; adı
yazmazsan geliştirme `compose.yaml`'ıyla aynı proje olur (Bölüm 4).

## 3. `deploy/smoke.sh`

1. `docker compose -p replay-smoke ... up -d --build --wait`
2. `say hello` run'ı → `succeeded` (kutu içinde CLI ile)
3. `pay` run'ı → onay bekler → onayla → `succeeded`
4. `/healthz` ve `/panel` (run'ın id'sini içeriyor mu)
5. worker `id -u` ≠ 0
6. `trap` ile **her durumda** `down -v`; hata varsa önce loglar basılır

`-p replay-smoke`: `down -v` hacimleri siler; gerçek bir yığının verisine
dokunmasın diye ayrı ad.

## 4. Yaşanan hata (öğren)

İlk deneme `name:` olmadan koştu. Compose, `replay` projesindeki mevcut
`postgres` servisini **aynı** sandı: geliştirme konteynerini yeniden yarattı ve
`replay_postgres_data` hacmini bağladı. Postgres şifreyi yalnız ilk kurulumda
okur; hacimdeki veri eski şifreyi tuttuğu için `migrate` "password
authentication failed" ile düştü. Veri silinmedi, ama bu şans eseriydi.

Çıkarım: (1) her yığına açık bir ad ver, (2) yıkıcı komut çalıştıran betikler
izole ad kullansın, (3) bir komutun etkisi beklediğinden genişse, durdur ve
bak, devam etme.

## 5. README ve onu denetleyen test

README'nin yeni yapısı: kısa tanım → hızlı başlangıç → mimari (Mermaid) →
**Garantiler** (I1–I8 tablosu, T1–T10 matrisi, "bitmiş proje" listesi) →
**Sınırlamalar** → eski bölümler.

`tests/test_readme_claims.py` üç şey denetler:

| Test | Yakaladığı hata |
|---|---|
| `test_the_readme_names_tests` | regex bozulup hiçbir şey bulmaz → test yanlışlıkla geçmesin |
| `test_every_test_the_readme_names_exists` | README'de adı geçen test yok / adı değişmiş |
| `test_every_file_the_readme_links_exists` | kırık yerel bağlantı |

Test, README'deki `` `yol::ad` `` kalıbını okur; `` `::ad` `` biçimi bir önceki
dosyanın devamıdır.

Dürüstlük: T3 testi gerçek `SIGSTOP` kullanmıyor (kalp atışı durmuş + sahte
saat), T5 için pytest yok (chaos testi). README bunu açıkça yazıyor.

## Kendin yaz

1. `Dockerfile`'ı bakmadan iki aşamalı yaz; migration neden bulunamazdı?
2. `docker-compose.prod.yml`'dan `name:` satırını sil, `docker compose config`
   ile proje adını gör (`docker compose -f docker-compose.prod.yml config |
   Select-String name`). Neden tehlikeli?
3. README'de bir test adını bozup `test_readme_claims.py`'yi çalıştır.
4. `deploy/smoke.sh`'a dördüncü bir kontrol ekle (ör. `GET /runs` en az 2 run
   döndürüyor).

## Sorular

1. Neden worker ve publisher'da healthcheck kapalı?
2. `service_completed_successfully` ile `service_healthy` farkı nedir?
3. Salt okunur kök dosya sistemi varken tool'lar nereye yazıyor?
4. `POSTGRES_PASSWORD` için neden varsayılan yok?
5. Duman testi neden gerçek yığınla aynı proje adını kullanmıyor?
6. CI'daki duman testi "temiz makinede çalışır" iddiasını nasıl kanıtlıyor?

<details><summary>Cevaplar</summary>

1. Portları yok; uydurma bir kontrol "sağlıklı" der ama hiçbir şey ölçmez.
   Asıl sağlık sinyali `restart` ve metrikler.
2. İlki "bir kez başarıyla bitti" (migration), ikincisi "şu an cevap veriyor"
   (Postgres, Redis).
3. `/sandbox`: adlandırılmış hacim, sahibi `replay`; `tmpfs` yalnız `/tmp`.
4. Bir varsayılan unutulup üretime çıkar. Zorunlu olunca boş bırakmak mümkün
   değil.
5. Sonunda `down -v` hacimleri siler.
6. CI her seferinde boş bir makinede imajı sıfırdan kurar ve README'deki
   adımları koşar. (Kendi bilgisayarımda katmanlar önbellekten geldi.)

</details>
