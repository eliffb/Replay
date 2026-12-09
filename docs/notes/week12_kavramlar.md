# Hafta 12 kavramları: paketleme, çalıştırılabilir README, dürüst sınırlar

Bu hafta yeni özellik yok. Var olan şeyi **başkasının çalıştırabileceği** hâle
getirdik ve her iddiayı bir kanıta bağladık.

## 1. Çok aşamalı (multi-stage) imaj

```
aşama 1 (build)   uv + bağımlılıkları kur ──┐
aşama 2 (çalışan)                           └─ yalnız sonucu kopyala
```

- **Neden:** uv ve önbellekleri çalışan imajda gereksiz. Boyut farkını
  ölçmedim; asıl kazanç daha az şey taşımak ve temiz katmanlar.
- **Katman sırası:** önce `pyproject.toml` + `uv.lock` ile bağımlılıklar, sonra
  kaynak. Kodu değiştirince bağımlılıklar yeniden kurulmaz (katman önbellekte
  kalır).
- **Tuzak:** `migrate.py` migration klasörünü kaynağın yanında arıyor
  (`Path(__file__).parents[2] / "migrations"`). Proje wheel olarak kurulsaydı
  yol site-packages'a düşerdi. Bu yüzden proje yerinde (editable) kurulu kalıyor
  ve iki aşamada yollar aynı (`/app`).

## 2. Root olmayan kullanıcı

Konteynerde root, "içeri giren her şeyi yapar" demek. `uid 10001` kullanıcısı
yalnız `/sandbox`'a yazabilir (tool'ların yazdığı tek yer). Compose ayrıca:

| Ayar | Ne yapar |
|---|---|
| `read_only: true` | Kök dosya sistemi salt okunur; `touch /app/x` hata verir |
| `tmpfs: [/tmp]` | Geçici dosyalar için bellekte yazılabilir yer |
| `cap_drop: [ALL]` | Linux yeteneklerinin hepsi kaldırılır |
| `no-new-privileges` | Süreç sonradan yetki kazanamaz |

Denedik: worker `/sandbox`'a `payments.log` yazdı (sahibi `replay`), `/app`'e
yazamadı.

## 3. Healthcheck ve "hazır" ne demek

`HEALTHCHECK` imajda, API için (`/healthz`). Worker ve publisher'ın portu yok;
onlarda kapalı (`healthcheck: disable: true`). Sebebi: uydurma bir kontrol
"sağlıklı" yalanı söyler.

`depends_on` koşulları:

- `service_healthy`: Postgres ve Redis hazır olana kadar bekle.
- `service_completed_successfully`: `migrate` bir kez çalışıp **başarıyla**
  bitmeden hiçbiri başlamaz. Migration patlarsa yığın ayağa kalkmaz (ilk
  denememde şifre uyuşmadığında tam böyle oldu, ve doğru davrandı).

## 4. Sır yönetimi

- `POSTGRES_PASSWORD` için **varsayılan yok**: `${POSTGRES_PASSWORD:?mesaj}`
  yazılmazsa compose açılmayı reddeder.
- Gerçek değer `.env.prod`'da; git'in yok saydığı dosya (`.env.*` yok sayılır,
  yalnız `*.example` dosyaları takip edilir).
- `.dockerignore` da `.env.*` ve videoları dışarıda bırakır: yoksa şifreli dosya
  build bağlamıyla Docker'a gider.

## 5. Supervisor: kim geri getiriyor?

Hafta 11'deki soru: Postgres ölünce worker'ı kim başlatıyor? Cevap: Docker'ın
`restart: unless-stopped`'u. Motor bunu kendisi yapmaz (bilerek: veritabanı
yokken "çalışıyormuş gibi" davranmaktan iyi). Üretimde bu rolü Kubernetes
ya da systemd oynar; compose dosyası bunu açıkça söylüyor.

## 6. Benim hatam: aynı proje adı

Compose proje adını **klasör adından** alır. Geliştirme `compose.yaml`'ı ile
yeni dosya ikisi de `replay` oldu. Sonuç: yeni yığın geliştirme konteynerlerini
**yeniden yarattı** ve geliştirme veritabanı hacmini bağladı. Şifre uyuşmadığı
için patladı; veri silinmedi (hacim duruyordu), ama şans eseriydi.

Düzeltme: `name: replay-prod`. Duman testi üçüncü bir ad (`replay-smoke`)
kullanır; çünkü sonunda `down -v` ile **hacimleri siler** ve gerçek bir yığının
verisine dokunmamalı.

Ders: yıkıcı komut (`down -v`) çalıştıran her betik kendi izole adını taşımalı.

## 7. Duman testi (smoke test)

`deploy/smoke.sh`: README'deki adımları aynen uygular (build, kalk, iki run,
biri onaylı), paneli ve "root değil" şartını kontrol eder, her şeyi siler.
CI'da her push'ta koşar. Amaç: README'nin "docker compose up" cümlesi **bir
gün sessizce bozulmasın**.

CI temiz bir makinedir; yani planın "temiz makinede README'yi izleyen biri"
kabul kriterinin gerçek testi orasıdır.

## 8. README'deki her iddia bir teste bağlı

`tests/test_readme_claims.py`: README'de `` `yol::test_adı` `` biçiminde geçen her
referansın dosyası ve fonksiyonu gerçekten var mı diye bakar; ayrıca README'nin
verdiği her yerel bağlantıyı kontrol eder. Testi **kırarak** denedik (bir adı
yanlış yazınca kırıldı).

README artık şunları taşıyor: mimari çizim (Mermaid, GitHub çizer), I1–I8
tablosu, T1–T10 matrisi, "bitmiş proje" listesi, ve **Sınırlamalar**.

## 9. Dürüst sınırlamalar neden en değerli bölüm

"Kimlik doğrulama yok", "tam bir kez yok", "sayılar laptoptan", "1000 run'lık
ölçümün neden düşük çıktığını bilmiyorum". Bir okuyucu bunları siz yazmazsanız
**kendi bulur** ve geri kalan her iddiaya güveni düşer.

## 10. Yapılmayanlar ve neden

| İş | Neden yapılmadı |
|---|---|
| VPS + Caddy + TLS (G2) | Sunucu, alan adı ve kimlik doğrulayan bir proxy gerekir; API'de giriş yok. Sizin hesabınız ve paranızla yapılır. |
| Kubernetes (G3) | Planda "bitmiş proje" listesinde yok, kırpma sırasında ilk. |
| Blog'u yayınlamak, paylaşım, başvuru | Sizin hesaplarınız; taslak hazır. |

## Günlük sorusu

"Bu projeyi 2 dakikada nasıl anlatırım?" Cevabı kendi sözlerinle yaz. İskelet:
(1) agent çökerse ne olur, (2) iş yaptıktan sonra çökerse neden ikinci kez
yapmıyor, (3) bunu nasıl kanıtladım, (4) neyi çözmedim.
