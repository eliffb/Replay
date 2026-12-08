# Hafta 11 Kavramları: Chaos, SDK, panel

## Chaos testi
Sistemi **yük altındayken** bilerek bozmak, sonra "ne olursa olsun doğru
kalmalıydı" dediklerini kontrol etmek. Soru "hata oldu mu?" değil (olacak),
"hatadan sonra veri ve yan etkiler doğru mu?".

| Parça | Bizde |
|---|---|
| Yük | Saniyede 2 yeni run (SDK ile) |
| Hata | `docker kill`, Toxiproxy gecikmesi, mock'un 429/500 cevapları |
| Kontrol | I1, I2, I5, I7; veritabanı ve yan etki defterleri |

**Steady state hipotezi:** "Hata bittikten bir süre sonra her run ya bitmiş ya
da insana soru sormuş olur ve hiçbir yan etki iki kez olmaz."

## Şansa bırakmamak
En tehlikeli an: yan etki yapıldı, sonucu henüz yazılmadı. Normalde
mikrosaniyeler sürer, rastgele kill oraya denk gelmez. `REPLAY_SLOW_AT` bu anı
1,5 saniyeye açıyor; runner tam o sırada öldürüyor ve kaç çağrının pencerede
olduğunu yazıyor. Aksi halde yeşil sonuç hiçbir şey kanıtlamayabilirdi.

## Kontrolleri kontrol etmek
Hiç kırmızı olmayan bir kontrol belki hiçbir şeye bakmıyordur.
`test_chaos_checks.py` veriyi kasten bozup her kontrolün bağırdığını gösterir.

## Toxiproxy
Araya giren TCP vekili: gecikme, kopma, bant sınırı HTTP API ile açılıp
kapatılır. `docker kill` "servis öldü"yü, Toxiproxy "ağ kötü"yü taklit eder.

## Supervisor
Postgres kapanınca worker ve publisher bilerek durur (yarım bilgiyle devam
etmezler). Onları yeniden başlatan bir şey gerekir: bizde Docker restart
politikası, gerçekte Kubernetes ya da systemd. Motor bunu kendisi yapmaz.

## SDK
Motoru kullanan programın göreceği yüz. HTTP API üzerinden konuşur; böylece
kullanıcı ne veritabanı parolası ne tablo yapısı bilir.

## ASGI transport
HTTP isteğini ağa çıkarmadan aynı process'teki uygulamaya vermek. CLI bu
sayede API sunucusu olmadan da SDK'yı kullanıyor: tek kod yolu.

## XSS ve CSP
Panel, modelin ve tool'ların yazdığı metni gösteriyor; bunlar güvenilmez.
- **Escaping:** `<script>` ekranda yazı olarak görünür, çalışmaz (Jinja
  autoescape).
- **Content-Security-Policy:** escaping'de bir hata olsa bile tarayıcı hiçbir
  script yüklemez. İki katman.
