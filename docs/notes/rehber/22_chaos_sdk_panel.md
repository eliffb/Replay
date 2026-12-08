# Rehber 22: Chaos testi, SDK, panel

`chaos/`, `sdk/`, `panel/`, `examples/issue_triage/`. Kavramlar:
[week11_kavramlar.md](../week11_kavramlar.md).

## 1. Chaos kontrolleri: `chaos/checks.py`

| Kontrol | Sorgu / yöntem |
|---|---|
| Kabul edilen run kayıp değil | API'nin döndürdüğü id'ler `runs`'ta var mı |
| Her run bitti ya da soruyor | `pending`/`running` yok; bekleyende `unknown_outcome` sorusu var |
| Vazgeçilen run yok | `failed`/`dead` yok |
| Geçmiş sağlam | seq 1..`last_seq`; fold'un durumu = `runs.status` |
| Yan etki iki kez değil | defterde her idempotency key bir kez, run başına bir |
| Kayıt ile gerçek uyuşuyor | her etkinin çağrısı var; `SUCCEEDED` çağrının etkisi var |
| Outbox boş | vakti gelmiş yayınlanmamış satır yok |

Yan etkiler neden dosyadan okunuyor? Veritabanı motorun **ne sandığını** söyler;
defter dış dünyada **ne olduğunu**. İkisini karşılaştırmak testin özü.

Reddedilen istek (500) kayıp run değildir: istemciye "olmadı" denmiştir.

## 2. Runner: `chaos/run.py`

```
temiz yığın → yük (ayrı thread) → hata, 10 sn ara, sıradaki → yükü durdur
→ run'lar durulana kadar bekle → kontroller → çıkış kodu
```

Öldürmeden önce `calls_in_the_window()`: yan etkisi yapılmış, kaydı yazılmamış
çağrı olana kadar bekler (`faults.slow_point`).

## 3. SDK: `sdk/client.py`

```python
with ReplayClient("http://localhost:8000") as client:
    run_id = client.start_run("merhaba", {"model": "single_tool"})
    run = client.wait(run_id)          # bitti ya da insan bekliyor
    print(client.state(run_id).output)
```

- `wait`, `waiting_approval`'da da döner: yoksa onayı verecek program sonsuza
  kadar beklerdi.
- 404 → `NotFoundError`, 409 → `ConflictError`.
- `replay(mode=...)`: `playback` ve `reexecute` istemcide hesaplanır; `live`
  yeni run açar ve yazan tool'ları onaya bağlar.
- `local()`: `_InProcess` taşıyıcısı isteği soketsiz, aynı process'teki API'ye
  verir.

Alternatif: CLI'ın veritabanına doğrudan yazmaya devam etmesi. O zaman iki yol
olurdu ve API'deki bir kural CLI'da unutulabilirdi.

## 4. API'ye eklenenler

`GET /runs`, `GET /runs/{id}/state`, `GET /approvals`, `GET /dlq`,
`POST /runs/{id}/requeue`.

## 5. Panel: `panel/views.py`

Sunucuda Jinja ile çizilir. Üç güvenlik önlemi: `autoescape=True`, CSP
`default-src 'none'`, gösterilen kayıt `scrub`'dan geçer. Yalnız okur: onay
düğmesi yok (CSRF koruması ve kimlik doğrulama gerekirdi).

`scrub` hazır olduğu için kullanıldı: `max_tokens` gibi alanları sır sanmaz,
yalnız tool argümanlarını ada göre gizler.

## 6. Örnek agent

`examples/issue_triage/agent.py`: her issue için bir run; yorum yazmak isterse
terminalde sorar. Issue sunucusu MCP, issue'lar `issues.json`. Mock modelde
etiketler **önceden yazılmış**; sınıflandırmayı gerçek model yapar.

## Kendin yaz

1. "İki farklı run aynı ödemeyi yaptı mı?" kontrolünü düşün: mevcut kontroller
   bunu yakalar mı? Hangi bilgi gerekirdi?
2. `chaos/run.py`'ye yeni bir hata ekle: `publisher`'ı öldür. Önce ne olacağını
   yaz, sonra `--only` ile koş.
3. `ReplayClient.wait`'i bakmadan yaz.
4. `views.py`'de `autoescape=True`'yu geçici olarak `False` yap ve
   `test_panel.py`'yi çalıştır. Hangi satır kırılıyor? Geri al.

## Sorular

1. Chaos sonunda `waiting_approval` run'lar neden başarısızlık sayılmıyor?
2. Postgres'i öldürünce worker'ı kim geri getiriyor?
3. SDK neden Postgres'e bağlanmıyor?
4. CSP varken escaping'e ne gerek var (ya da tersi)?
5. Kill anında pencerede 0 çağrı olsaydı yeşil sonuç ne anlama gelirdi?

<details><summary>Cevaplar</summary>

1. E-postanın gidip gitmediği bilinemiyor. Sormak doğru davranış; tekrar
   göndermek I2'yi bozardı.
2. Docker'ın restart politikası. Motorun içinde bunu yapan bir şey yok.
3. Her kullanıcı parola ve tablo yapısını bilmek zorunda kalırdı; şema
   değişince bütün istemciler bozulurdu.
4. Biri bozulursa öteki tutsun diye. CSP script'i engeller ama enjekte edilmiş
   sahte bir formu ya da bağlantıyı escaping engeller.
5. En tehlikeli senaryo hiç denenmemiş olurdu.

</details>
