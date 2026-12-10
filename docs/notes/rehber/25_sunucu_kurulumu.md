# 25 — Gerçek sunucuya kurulum (Hafta 13)

Rehber: `deploy/VPS.md`. Burada yaşananlardan çıkan dersler var.

## Ne kuruldu
Oracle Cloud Always Free, Amsterdam, Ubuntu 24.04, Arm, 2 vCPU / 12 GB. Alan adı: ücretsiz DuckDNS.
Yığın (Postgres, Redis, API, 2 worker, publisher, Caddy) boşta yaklaşık 420 MB RAM kullandı.
Doğrulananlar: sertifika otomatik alındı, token'sız `/panel` 401, doğru token 200 (Bearer ve tarayıcı
Basic), mock run ve gerçek Claude run'ları (onaylı ödeme dahil) `succeeded`, SDK dışarıdan HTTPS +
token ile çalıştı, yedek alınıp geçici veritabanına geri yüklendi (run sayısı aynı: 4 = 4).

## Yaşanan tuzaklar (ve dersler)
| Tuzak | Ders |
|---|---|
| "İkamet ettiği bölge" alanında Türkiye çıkmadı | Alan ülke değil **veri bölgesi (home region)**; Oracle'ın Türkiye'de bölgesi yok, Amsterdam seçildi. Çeviri yanıltabilir, açıklama metnini oku. |
| Genel IP anahtarı kilitliydi | Yeni VCN kısayolu takılıyor; ağı **önce VCN sihirbazıyla** kur, sonra seç. |
| DuckDNS'e kendi IP'miz yazıldı | Form ziyaretçinin IP'sini doldurur. `nslookup` ve `ssh` ile **kanıtla**: bağlanamadık, bu yüzden fark ettik. |
| Makine Ubuntu 20.04 çıktı | Varsayılan imaj eski olabilir; bağlanınca `os-release`'e bak, desteği biten sistemi internete açma. Silip 24.04 ile yeniden kurduk. |
| OCPU alanı `20` olmuştu | Ücretsiz sınırı aşıp fatura çıkarabilirdi. Özet ekranında rakamları oku. |
| Oracle imajında iptables son kuralı REJECT | Güvenlik **iki yerde**: bulutun Security List'i ve makinenin kendi duvarı. Her ikisini aç. |
| Yarıda kesilen komut aslında çalışmıştı | Kesmek geri almak değildir; sonucu sorgulayıp (salt okunur) gerçek durumu öğren. |

## Yedekleme
`deploy/backup.sh`: `pg_dump | gzip`, 7 gün saklar, çok küçük dosyayı başarısız sayar. Cron: her gece 03:15.
**Yedek geri yüklenmedikçe yedek sayılmaz**: bu yüzden geçici veritabanına geri yükleyip sayıları
karşılaştırdık. Yedekler verinin olduğu diskte durur: sunucu kaybına karşı başka yere kopyalanmalı.

## Hâlâ eksik
İzleme ve alarm yok, hesap sistemi yok (tek token), hız sınırı yok, yedek başka diske gitmiyor.

## Lab 22: Sunucuyu yokla
| Deney | Bak | Anlaman gereken |
|---|---|---|
| `curl -s -o /dev/null -w "%{http_code}" https://<alan>/panel` | 401 | token'sız hiçbir şey okunmaz |
| Aynısı `-H "Authorization: Bearer <token>"` ile | 200 | doğru token |
| `curl https://<alan>/healthz` | 200 | sağlık ucu açık (kasıtlı) |
| Sunucuda `bash deploy/backup.sh`, sonra `ls ~/backups` | yeni dosya | yedek çalışıyor |
| `crontab -l` | 03:15 satırı | gece otomatik |
