# Hafta 9: Kavramlar (replay ve eval)

Bu not genel bilgime dayanıyor; planın okuma listesindeki yazıları (Hamel
Husain, Eugene Yan, Temporal) senin yerine okuyup doğrulamadım. Okurken burayı
kontrol listesi gibi kullan.

## 1. "Tekrar oynatmak" iki ayrı soru

| Soru | Mod | Benzetme |
|---|---|---|
| **O gün ne oldu?** Motorum aynı şekilde davranıyor mu? | Playback | Maç tekrarını izlemek |
| **Yeni sürüm ne yapardı?** | Re-execution | Aynı pozisyonu yeni oyuncuyla, rakip hamleleri sabit |
| **Gerçekte ne yapar?** | Live | Yeni bir maç |

## 2. Determinizm

Bir programı tekrar oynatabilmek için aynı girdiler aynı çıktıyı vermeli.
Dışarıdan gelen her "rastgele" şey kayda alınıp geri verilir:

| Kaynak | Bizde |
|---|---|
| Model cevabı | `LlmResponded` |
| Tool sonucu | `ToolResulted` |
| Saat, rastgele bekleme | `retry_at`, `expires_at` |
| İnsan kararı | `ApprovalDecided` |
| Id'ler | kayıttaki `run_id` ve tool çağrı id'leri |
| Tool sırası | sırayla çalışıyorlar, paralel yok |

Temporal gibi sistemler de aynı fikre dayanır: kod tekrar çalışır, dış dünyanın
cevapları geçmişten okunur.

## 3. Kanonik hash

`{"a":1,"b":2}` ile `{"b":2,"a":1}` aynı değerdir ama metni farklıdır. Hash
almadan önce anahtarlar sıralanır. Postgres `jsonb` anahtar sırasını
saklamadığı için bu şart.

## 4. Strict mod

Kayıtta olmayan bir şey istenince "en yakınını ver" demek, testin yeşil kalıp
yanlış şeyi doğrulamasına yol açar. Bu yüzden: bulunamadıysa **hata**.

## 5. Eval

Eval, "agent işini doğru yapıyor mu?" sorusunun tekrarlanabilir hâli.

| Skorlayıcı | Ne zaman? | Zayıflığı |
|---|---|---|
| Tam eşleşme | Etiket, sayı | Gerçek modelde kelime oynar |
| Regex / JSON schema | Biçim önemliyse | İçeriğin doğruluğuna bakmaz |
| Tool dizisi | Davranış önemliyse | Doğru ama farklı yol da kalır |
| LLM-as-judge | Serbest metin | Yanılabilir, kandırılabilir, maliyetli |

Sıra önemli: programın kesin kontrol edebildiğini programla kontrol et; yargıcı
en sona bırak ve **kendi etiketlediğin örneklerle** ne kadar isabetli olduğunu
ölçmeden güvenme.

## 6. Regresyon testi

Bozuk bir davranışı bir kez gördüysen onu teste çevir; geri gelirse CI söylesin.
Eval'ler en iyi gerçek hatalardan birikir.

## Mülakat soruları

1. Playback geçiyorsa yeni prompt'um güvenli mi?
2. Re-execution neden tool'ları gerçekten çalıştırmıyor?
3. Kayıtta olmayan bir tool çağrısı gelirse ne yapmalı?
4. Diff neden istekleri değil davranışı karşılaştırıyor?
5. LLM yargıcı neden tek başına karar vermemeli?

<details><summary>Cevaplar</summary>

1. Hayır. Playback modeli hiç çağırmaz; yeni prompt'u görmez.
2. Yan etki üretirdi (ikinci ödeme) ve sonuçlar değişirse fark hangi sürümden
   geldi bilinemezdi.
3. Durmak. Uydurulan bir sonuçla devam etmek karşılaştırmayı anlamsız kılar.
4. Prompt değişince her istek zaten farklıdır; bu hiçbir şey söylemez.
5. O da bir modeldir: tutarsız olabilir, değerlendirdiği metin onu
   yönlendirebilir.

</details>
