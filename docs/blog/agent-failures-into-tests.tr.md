# Agent hatalarını testlere nasıl çevirdim

Bir AI agent, modeli çağıran ve sonra bir şeyler yapan bir döngüdür: e-posta
gönderir, karttan para çeker, dosya yazar. Süreç tam ortasında ölürse döngünün
bir yerden devam etmesi gerekir. O zaman tek önemli soru şudur: en son yaptığı
şey gerçekten oldu mu?

Bunun ne kadarının umutla değil testle cevaplanabileceğini öğrenmek için
agent'ları dayanıklı çalıştıran küçük bir motor yazdım:
[Replay](https://github.com/eliffb/Replay). Aşağıda öğrendiklerimi, beni
şaşırttıkları sırayla anlatıyorum.

## Bir run, bir kayıttır

Bir run'ın her adımı (modelin isteği, cevabı, bir tool çağrısı, sonucu) sıra
numarasıyla PostgreSQL'e eklenen bir olaydır (event). Run'ın durumu saklanmaz;
olaylar katlanarak (fold) hesaplanır. Ölen bir worker geride kaydı bırakır,
başka bir worker o kaydı katlar ve kaldığı yerden devam eder.

Bu yeni bir fikir değil (adı event sourcing), ama planlamadığım bir yan etkisi
var: hata bir girdiye dönüşüyor. Bir worker'ı tam istediğim noktada
öldürüp geride bıraktığı kayda bakabiliyorsam, hata bir hikâye değil, bir test
senaryosudur.

## Üç hata, üç test

Worker, yan etkiden sonra ama sonucu yazmadan önce ölür. En ilginci bu.
E-posta gitti, kayıt bunu söylemiyor. Yeniden denersen e-posta iki kez gider;
atlarsan kaybolabilir. Motor, bir tool çalışmadan önce çağrının başladığını
yazar. Yeni bir worker sonucu olmayan bir başlangıç bulursa tool'a çağrının
olup olmadığını sorar (bir ödeme sorgulanabilir). Tool söyleyemiyorsa run
durur ve karara bir insan verir.

Test, gerçek worker süreçlerini bir ödeme tool'u ve bir e-posta tool'u
çağırırlarken rastgele noktalarda 100 kez öldürüyor, sonra dış dünyada gerçekte
ne olduğunu sayıyor (onu temsil eden bir dosyadan):

| Tool | Run'ın sonu | Yan etki | Run sayısı |
|---|---|---:|---:|
| ödeme | başarılı | 1 | 22 |
| e-posta | başarılı | 1 | 14 |
| e-posta | insan bekliyor | 1 | 11 |
| e-posta | insan bekliyor | 0 | 6 |

Hiçbir yan etki iki kez olmadı. Son iki satıra bak: 17 e-posta run'ında motor
bilemedi ve sormakta haklıydı: 11'inde e-posta gitmişti, 6'sında gitmemişti.
Her iki yönde de yapılan bir tahmin zaman zaman yanlış olurdu. Hedefe bu yüzden
"tam bir kez" (exactly once) değil, "etkili olarak bir kez" (effectively once)
diyorum.

**Worker ölmedi, donmuş.** Bir dakika duraksayan bir süreç (uzun bir çöp
toplama, uykuya giren bir laptop) kiralamasını (lease) kaybeder, başka bir
worker devralır, sonra ilki uyanıp yazar. Her kiralama yalnızca büyüyen bir
sayı taşır ve veritabanı eski sayıyla gelen yazıyı reddeder. Test, bir
worker'ı model çağrısının ortasında donduruyor, sahte bir saati kiralamasının
ötesine alıyor, ikinci bir worker'ın run'ı bitirmesini bekliyor ve sonra
birincisini uyandırıyor. Birinci worker'ın tek bir yazısı bile geçmiyor.

**Run oluşturulurken Redis kapalı.** Run ve kuyruk mesajı tek bir Postgres
işleminde yazılır (outbox); ayrı bir yayıncı (publisher) mesajı elinden
geldiğinde Redis'e kopyalar. Test, Redis'e ulaşılamıyorken run'lar oluşturuyor,
Redis'i geri getiriyor ve her mesajın ulaştığını, outbox'ta hiçbirinin
kalmadığını kontrol ediyor.

## Sonra her şeyi aynı anda boz

Tek tek hataları doğru yapmak kolay. Chaos testi tüm yığını başlatıyor ve yeni
run'lar gelirken bir worker'ı, tüm worker'ları, Redis'i, Postgres'i ve modeli
öldürüyor, ağı yavaşlatıyor. Sonra veritabanına karşı yedi ifadeyi kontrol
ediyor, örneğin *hiçbir yan etki iki kez olmadı* ve *kabul edilen her run ya
bitti ya da insana soruyor*. Son tam koşuda 269 run kabul edildi; 264'ü
başarılı, 5'i bir insanı bekliyor (worker öldüğünde e-postaları yoldaydı). On
iki run ölü bir worker'dan devralındı.

Tekrar edeceğim iki şey var. Başarısız olamayan bir kontrol hiçbir şey
kanıtlamaz; bu yüzden her ifadeyi bilerek bozup kontrolün bunu söylemesini
bekleyen bir test var. Ve beni asıl şaşırtan: zamanımın çoğu motora değil,
çıktıyı okumaya gitti. Çökme loglarında "generator didn't yield" ve "event
loop stopped" vardı; bunlar benim kodumdaki hata gibi duruyor. Aslında beklenen
bir bağlantı hatasının çevresinde bir traceback biçimlendiricisinin bağlam
olarak bastığı kaynak kodu satırlarıydı. Biçimlendiriciyi kapattım ve sonraki
koşuda yalnızca gerçek hatalar göründü.

## Hem hata raporu hem test

Bir run eksiksiz bir kayıt olduğu için ağ olmadan geri oynatılabilir (her
seferinde aynı cevap) ya da kayıtlı tool sonuçları geri beslenirken farklı bir
prompt veya modelle yeniden çalıştırılabilir. O zaman ilk fark, davranışın
değiştiği noktadır:

```
First difference at line 1:
- call echo {"text":"The app crashes when I press save."}
- answer label: bug
+ answer label: question
```

`replay to-test <run>` bir run'ı, kaydı fixture olan bir pytest dosyasına
çeviriyor. Üretimde bir şey ters gittiğinde, ters giden run'ın kendisi
regresyon testidir; yalnız aracın tanıyıp sildiği sırlar çıkarılır. Hepsini
tanıyamaz, bu yüzden dosyayı commit etmeden önce oku.

## Yapmadıkları

Kimlik doğrulaması yok, tek bir veritabanı ve tek bir Redis var (yük devri
yok) ve ölçtüğüm her sayı bir laptoptan ve senaryolu bir sahte modelden geliyor.
README'deki prompt injection tablosu, veri dışarı gönderebilen bir tool'a sahip
bir agent'ın yine de veri gönderecek şekilde kandırılabildiğini gösteriyor. Buna
karşı bir savunma henüz yok; mesele, agent'a bu tür kaç tool verdiğin.

Testler, chaos koşusu ve ölçümler depoda; README her iddianın arkasındaki testin
adını veriyor (bir test de adların gerçek olduğunu kontrol ediyor). Çalıştırmak
için Docker yeterli:

```bash
cp .env.prod.example .env.prod
docker compose --env-file .env.prod -f docker-compose.prod.yml up -d --build --wait
```
