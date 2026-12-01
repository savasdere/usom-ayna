# USOM aynası

USOM zararlı bağlantı listesini saatte bir güncelleyip `usom/url-list.txt` olarak yayımlar.
Liste yalnız kamuya açık kaynaklardan üretilir (USOM API'si ve açık aynalar); gizli bilgi içermez.

- Güncelleme: GitHub Actions, saat başı (`usom-ayna` iş akışı), ücretsiz
- Dosya: `usom/url-list.txt` — her satırda bir alan adı ya da URL, `#` ile başlayan satırlar yorum
- Kaynak bilgisi: iş akışı günlüğünde (`usom-state.json`: `api` ya da `ayna:...`)
- Liste değişmediyse boş commit oluşmaz

## Panoya bağlama

İhbar panelinde **Ayarlar → USOM erişimi → Ayna adresleri** alanına:

```
https://raw.githubusercontent.com/<kullanıcı>/<depo>/main/usom/url-list.txt
```

Yazıp kaydedin, sonra **Bağlantıyı sına** ile doğrulayın.

## Notlar

- Depo **herkese açık** olmalı: özel deponun ham adresi kimlik doğrulaması ister, panel token göndermez.
- Liste ~11 MB'tır; her güncelleme tek dosyayı yeniler (git sıkıştırır).
- Araç, 100.000 kaydın altındaki ya da önceki sayının %80'inden küçük listeyi yayımlamaz.
