# Rehber 14: Final sınavı

Önceki bölümleri bitirdiysen, "kendi elimle yazdım" diyebilmek için bunları
yapabilmelisin. Notlara bakmadan.

## A. Tahtada çiz (her biri 5 dakika)

1. Bir run'ın oluşturulmasından `RunSucceeded`'a kadar geçtiği her süreç,
   tablo ve Redis komutu.
2. `single_tool` senaryosunun 13 event'i, sırasıyla, her birinde
   `RunState`'in hangi alanının değiştiği.
3. Zombi worker senaryosu: zaman çizelgesi, token'lar, hangi SQL'in
   reddettiği.
4. Publisher'ın XADD'den sonra çökmesi: hangi satırlar, ne tekrar gider,
   neden zararsız.

## B. Bakmadan yaz (her biri 15–30 dakika)

Boş bir klasörde, sonra testlere karşı çalıştır:

| # | Yaz | Test et |
|---|---|---|
| 1 | `append_event` | `test_event_log.py` |
| 2 | `fold.apply` | `tests/unit/test_fold.py`, property testleri |
| 3 | `drive` | `test_resume.py`, `test_agent_scenarios.py` |
| 4 | `leases.acquire` ve `check` (SQL dahil) | `test_leases.py` |
| 5 | `publish_batch` ve `sweep_orphans` | `test_queue.py` |
| 6 | `Worker.work_on` ve `_handle` | `test_worker.py`, `test_queue.py` |

Yöntem: gerçek dosyayı geçici olarak kendi sürümünle değiştir (`git stash`
veya kopyala), testleri çalıştır, sonra `git checkout -- <dosya>` ile geri al.

## C. "Neden?" soruları (mülakat tarzı)

Her birine 2–3 cümlelik cevap verebilmelisin:

1. Event sourcing neden? Sadece `runs` tablosu yetmez miydi?
2. `seq` neden sayaç + `FOR UPDATE`?
3. `apply` neden saf olmalı?
4. `LlmRequested` neden cevaptan ayrı ve isteğin tamamını saklıyor?
5. Sonucu belirsiz tool çağrısında ne yapıyoruz ve neden?
6. Kod neden `datetime.now()` çağıramıyor?
7. Lease neden tek başına yetmez?
8. `check` neden `FOR SHARE` kullanıyor?
9. Outbox hangi problemi çözüyor? Bedeli ne?
10. Teslim neden at-least-once, etki neden tek?
11. Sweeper olmasa ne kaybederdik?
12. `XAUTOCLAIM` süresi neden lease TTL'den uzun?
13. Heartbeat neden ayrı bağlantıda ve neden event loop'u bloklamamak şart?
14. `STOPPED` olunca mesaj neden onaylanmıyor?
15. Redis tamamen giderse ne kaybedilir?
16. Timeout neden "olmadı" demek değil?
17. Retry neden `sleep` ile değil event + gecikmeli outbox ile?
18. Jitter olmasaydı ne olurdu?
19. Exactly-once yan etki veriyor muyuz? Tam olarak ne söz veriyoruz?
20. İzin kontrolü neden modelin dışında ve tek yerde?
21. Onay beklemek neden bellekte değil event ile?
22. Cevap gelmezse neden "hayır"?
23. MCP neden adapter, çekirdek değil?
24. Prompt injection'a karşı neyi çözdün, neyi çözemedin?
25. `traceparent` neden hem Postgres'te hem mesajda?
26. `run_id` neden metrik etiketi değil?
27. Playback ile re-execution farkı nedir, hangisi ne zaman?
28. Replay'in "aynı" olduğunu hangi koşulda iddia edebilirsin?
29. En büyük darboğaz neydi, nasıl buldun, nasıl düzelttin?
30. Kapalı ve açık yük modeli farkı nedir?
31. Chaos testinin hiçbir şey kanıtlamadığı bir yeşil sonuç nasıl olur?
32. SDK neden veritabanına değil API'ye konuşuyor?
33. Dockerfile neden iki aşamalı ve proje neden wheel olarak değil yerinde kurulu?
34. Compose proje adı neden önemli? Hangi hata bunu öğretti?
35. README'deki bir iddianın yanlış çıktığını hangi test yakalar?

## D. Sistemi kır (deneyler)

| Deney | Beklenen |
|---|---|
| Run çalışırken worker'ı `Stop-Process -Force` ile öldür | ~60 sn sonra diğer worker devralır, run biter |
| `docker stop replay-redis`, run oluştur, sonra başlat | Publisher uyarır, Redis gelince run işlenir |
| Worker'ı Ctrl+C ile bir kez durdur | Elindeki eylemi bitirir, run `running` kalır, mesaj onaylanmaz |
| `REPLAY_CRASH_AT=after:LlmResponded` ile worker | 137 ile çıkar; 31 sn sonra devam eden worker LLM'e o adım için tekrar gitmez |
| psql'de `UPDATE events SET type='x'` | Trigger reddeder |

## E. Bilinen sınırlar (projenin sahibi bunları bilir)

- Claim aldıktan sonra donan zombi worker tool'u yine çalıştırabilir.
- `reconcile`, dış işlem hâlâ sürerken "yok" derse tool iki kez çalışabilir.
- API'de kimlik doğrulama yok; ulaşan herkes onaylayabilir.
- `LlmRequested`/`LlmResponded` içindeki argümanlar gizlenmiyor.
- İzinli bir gönderme tool'u olan agent veri sızdırabilir (injection'ın tam
  çözümü yok).
- MCP yalnız stdio; çağrı başına process; sunucu kapalıysa worker açılmaz.
- Ölen process'in gönderilmemiş telemetrisi kaybolur; maliyet tahmindir.
- Motorun yazdığı biçim değişirse eski fixture'lar kırılır; re-execution ilk
  yeni çağrıda durur.
- Onay süresinin dolması publisher'a bağlı.
- 429 beklemeleri de deneme bütçesinden yer.
- Mesajın teslim sayısı kullanılmıyor; ölü consumer adları Redis grubundan
  silinmiyor.
- Worker yeniden başlayınca kendi PEL'ini (`XREADGROUP ... 0`) okumuyor;
  60 sn `XAUTOCLAIM`'i bekliyor.
- Outbox, `tool_executions`, `dead_letters` hiç temizlenmiyor; publisher 0,2 sn'de bir yokluyor (`LISTEN/NOTIFY`
  ile kaldırılabilir).
- Lease süresi worker saatiyle hesaplanıyor (NTP varsayımı).
- `LlmRequested` tüm konuşmayı saklıyor: depolama adım sayısının karesiyle
  büyür.
- Bir worker process'i ~10 run/s'de CPU'ya takılıyor; her event 6-8
  gidiş-dönüş.
- Slotlu worker çökünce 8 run birden kesilir; her worker 16 bağlantı tutar.
- Yük testi mock modelle, tek makinede; gerçek kapasiteyi söylemez.
- Worker/publisher veritabanını kaybedince durur; supervisor gerekir.
- Chaos testi tek makinede: ağ bölünmesi, disk dolması, saat kayması
  denenmiyor.
- Panel ve API kimliksiz; SDK senkron.
- Yığın tek Postgres ve tek Redis, yük devretme yok; imaj taraması CI'da yok.
- Gerçek sunucuya TLS'li dağıtım ve Kubernetes yapılmadı; duman testi yalnız
  mock modeli dener.

Bunların her biri için "neden şimdilik kabul ettik?" sorusunu cevaplayabiliyorsan,
proje senindir.
