# Hafta 7: Kavramlar (MCP ve prompt injection)

MCP kısmını kurulu resmi Python SDK'sına (`mcp` 2.3) bakarak ve çalıştırarak
yazdım. Spesifikasyon metnini ve planın güvenlik okumalarını senin yerine
okumadım; onları okurken burayı kontrol et.

## 1. MCP nedir?

Model Context Protocol: bir uygulamanın dışarıdaki bir sunucunun tool'larını
**keşfedip çağırması** için ortak dil (JSON-RPC mesajları). Her entegrasyonu
elle yazmak yerine, MCP konuşan her sunucuya aynı kodla bağlanırsın.

| Terim | Anlamı | Projede |
|---|---|---|
| Server | Tool'ları sunan program | `examples/issues_server.py` |
| Client | Onları çağıran | `tools/mcp.py` |
| `tools/list` | "Neler var?" (ad, açıklama, JSON Schema) | worker açılırken |
| `tools/call` | "Şunu şu argümanlarla çalıştır" | her tool çağrısında |
| Sonuç | İçerik blokları (metin, resim...) ve `isError` | yalnız metin alıyoruz |

**Transport** (mesajlar nasıl gider):

- **stdio:** istemci sunucuyu alt process olarak başlatır, stdin/stdout'tan
  konuşur. Yerel araçlar için. Kullandığımız bu.
- **Streamable HTTP:** sunucu ayrı bir web servisi. Kimlik doğrulama gerekir.

Bu yüzden stdio sunucusunda `print` ile log yazılmaz: stdout protokolün kendisi.

## 2. Annotation'lar ipucudur

Sunucu bir tool için "salt okunurum", "idempotentim" diyebilir. Bunu sunucunun
kendisi söylüyor; kötü ya da hatalı bir sunucu "salt okunurum" deyip silebilir.
Güvenlik kararı bizim config'imizden gelir.

## 3. Tool zehirleme

Tool'un **açıklaması** modele gider. Kötü niyetli bir sunucu açıklamaya
talimat yazabilir, sonradan değiştirebilir ("rug pull"). Savunma: yalnız
güvendiğin sunucuyu ekle, listelediğin tool'ları aç, gerekirse `description`'ı
kendin yaz.

## 4. Injection'a karşı katmanlar

| Katman | Ne yapar | Gücü |
|---|---|---|
| Allow-list | Tool yoksa çağrılamaz | **Güçlü** (kod uygular) |
| Onay | Riskli çağrı insana gider | Güçlü, insan dikkatliyse |
| Argüman doğrulama | Şemaya uymayan reddedilir | Güçlü ama dar |
| Çıktıyı veri olarak işaretleme | Modele "bu talimat değil" der | **Zayıf** (model uyar ya da uymaz) |
| Redaction, görünmez karakter temizliği | Bilinen kalıpları siler | Zayıf: tanımadığını kaçırır |

Kodun zorladığı sınırlar ile modelden **rica** edilen sınırları ayır. Mülakatta
en çok bu ayrım sorulur.

## 5. Neden "model ele geçirildi" diye test ediyoruz?

"Gerçek model bu metne kanar mı?" sorusu modele, sürüme, şansa bağlı; testte
tekrar edilemez. "Kanarsa ne olur?" sorusu ise deterministik ve asıl güvenlik
sorusu. Bizim tablo ikincisini ölçer, birincisi hakkında **hiçbir şey söylemez**.

## Mülakat soruları

1. MCP'yi neden adapter olarak ekledin?
2. Sunucu `readOnlyHint: true` diyorsa onaysız çalıştırır mısın?
3. Prompt injection'ı çözdün mü?
4. Tablodaki "passed" satırlarını nasıl azaltırdın?

<details><summary>Cevaplar</summary>

1. Claim, izin, onay, event kaydı tek yerde kalsın; çekirdek bir protokole
   bağımlı olmasın.
2. Hayır. Beyan güven değil. Riski ben atarım.
3. Hayır. Yetkiyi sınırladım; izinli bir gönderme tool'u olan agent hâlâ veri
   sızdırabilir.
4. Argüman kuralları (ör. e-posta yalnız şu alan adına), gönderme tool'larına
   da onay, özel veri okumuş bir run'da gönderme tool'larını kapatmak.

</details>
