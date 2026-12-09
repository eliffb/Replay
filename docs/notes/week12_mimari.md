# Hafta 12: ne yapıldı, nasıl denenir, senin payına düşenler

## Plan ve durum

| Gün | İş | Durum |
|---|---|---|
| G1 | Dockerfile (çok aşamalı, root değil, healthcheck), `docker-compose.prod.yml`, gizli değerler | Yapıldı |
| G2 | VPS'e deploy (opsiyonel) | Yapılmadı: sunucu, alan adı ve giriş yapan bir proxy gerekir |
| G3 | Kubernetes (opsiyonel) | Yapılmadı: bitmiş proje listesinde yok |
| G4 | README | Yapıldı: mimari, hızlı başlangıç, garantiler, matris, sınırlamalar |
| G5 | ADR'ler ve test matrisi bağlantısı | Yapıldı: ADR-012, ADR dizini, matris + otomatik kontrol |
| G6 | Blog, paylaşım, video, başvuru | Blog yazıldı; video elinde; paylaşım ve başvuru senin |

Kabul kriteri: "Temiz bir makinede README'yi izleyen biri `docker compose up`
ile demoyu çalıştırabiliyor; 12 maddelik liste işaretli."

- 12 madde README'de işaretli, her birinin kanıtı bağlı.
- "Temiz makine": benim bilgisayarımda katmanlar önbellekten geldi, o yüzden
  gerçek sınav **CI'daki** `deploy/smoke.sh` adımı (her seferinde boş bir makine).
  İtince sonucu o verecek.

## Dosyalar

| Dosya | Ne |
|---|---|
| `Dockerfile` | İki aşama, `uid 10001`, `/sandbox`, API healthcheck'i, uv sabit sürüm |
| `docker-compose.prod.yml` | Postgres, Redis, migrate (bir kez), mock-llm, api, publisher, 2 worker |
| `.env.prod.example` | `POSTGRES_PASSWORD` (boş: doldurmadan açılmaz), port, Gemini seçeneği |
| `deploy/smoke.sh` | README adımlarını koşan duman testi |
| `.github/workflows/ci.yml` | Duman testi adımı eklendi |
| `chaos/compose.yaml` | İmajın healthcheck'i worker'lar için kapatıldı |
| `README.md` | Baştan düzenlendi; bölümler aşağıda |
| `docs/adr/012-…md`, `docs/adr/README.md` | Yeni ADR ve dizin |
| `docs/blog/agent-failures-into-tests.md` | Blog yazısı |
| `tests/test_readme_claims.py` | README'deki test adları ve bağlantılar gerçek mi |
| `.dockerignore`, `.gitignore` | `.env.*`, videolar |

## Denediklerim

```text
docker compose -p replay-smoke ... up -d --build --wait   → 7 servis sağlıklı
replay runs create "say hello"                            → succeeded
replay runs create "pay" --tool fake_payment              → onay istedi, onaylayınca succeeded
GET /healthz, /panel                                      → 200
worker: id -u = 10001; /sandbox/payments.log sahibi replay; /app'e yazılamıyor
bash deploy/smoke.sh                                      → "smoke test passed", ~38 sn, geriye konteyner kalmadı
chaos/run.py --only worker --only redis --only llm        → yeni imajla 7/7 PASS
Postgres 15 sn durdur, geri aç, run oluştur                → worker'lar 1, publisher 4 kez yeniden başladı; run ~65 sn sonra succeeded
```

## Elle denemek için

```powershell
copy .env.prod.example .env.prod        # POSTGRES_PASSWORD'e bir değer yaz
docker compose --env-file .env.prod -f docker-compose.prod.yml up -d --build --wait
docker compose --env-file .env.prod -f docker-compose.prod.yml exec api replay runs create "say hello" --model single_tool
docker compose --env-file .env.prod -f docker-compose.prod.yml exec api replay runs list
# tarayıcı: http://127.0.0.1:8000/panel
docker compose --env-file .env.prod -f docker-compose.prod.yml down      # -v verileri de siler
```

Not: geliştirme yığınını (`compose.yaml`) ve bu yığını aynı anda çalıştırabilirsin;
proje adları ayrı (`replay` ve `replay-prod`), portlar çakışmaz (geliştirmede
Postgres 5432, bunda yayınlanmıyor; API yalnız bunda 8000).

## Senin payına düşenler

1. **Blog'u oku ve kendi sözlerinle düzelt.** "Ben" diliyle yazdım; yayınlayacağın
   yer (kendi sitesi, Medium, dev.to) senin. Sayıların hepsi README'deki
   sonuçlardan. Beğenmediğin cümleyi değiştir, sayıyı değiştirme.
2. **Paylaşım taslakları** (İngilizce, blog dilinde; istersen Türkçeye çevir):

   LinkedIn:
   > I built a small engine that runs AI agents durably, and tested it by
   > killing it. 100 random kills while workers called a payment tool and an
   > e-mail tool: no side effect happened twice. Where nobody could tell
   > whether an e-mail had gone out (17 runs; in 11 it had, in 6 it had not),
   > the run stopped and asked a person. Write-up, tests and the chaos run:
   > <blog bağlantısı>

   X:
   > Agents crash after the side effect, before they write it down. Retrying
   > sends the e-mail twice. I wrote an engine that stops and asks instead, and
   > killed it 100 times to check. Post + repo: <bağlantı>

   Üç cümleyi doğrula: "100 random kills" ✓ (kill testi), "no side effect
   happened twice" ✓, "17 runs; 11/6" ✓ (README kill testi tablosu).
3. **Demo videosu:** `Screen Recording 2026-12-09 002032.mp4` iyi bir kayıt
   (git'e girmez). Yüklemek istersen YouTube'da "liste dışı" yap, bağlantıyı
   README'deki GIF'in altına ekletebilirsin. Tek başına GIF de yeterli.
4. **Başvuru kampanyası:** CV'ne tek satır: "durable agent execution engine:
   100x kill test, 0 duplicate side effects". Sayı yalnız kendi koşturduğunda
   doğru olur: `uv run pytest -m chaos -s`.
5. **GitHub deposu ayarları** (web arayüzü, hesabın): kısa açıklama, konular
   (`ai-agents`, `event-sourcing`, `chaos-engineering`). Bunu ben yapmıyorum.
6. **Günlük sorusu** ("Bu projeyi 2 dakikada nasıl anlatırım?"): `week12_kavramlar.md`
   sonundaki iskeleti kendi sözlerinle doldur.

## Hafta 13–14 için aklımda tuttuklarım

- README'de bilinen eksikler: 1000 run'lık ölçümün düşük çıkma sebebi bilinmiyor;
  worker başına CPU darboğazı açık.
- Duman testi yalnız mock modeli dener.
- İmaj taraması (`trivy` vb.) CI'da yok.
