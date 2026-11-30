# GÖKSEL — Sivil Hava Sahası ve Spotter Radarı

Türkiye ve çevresindeki sivil hava trafiğini canlı izleyen, radar temalı bir web uygulaması.
Haritada seçilen bölge gerçek bir radar gibi taranır; uçaklar alana girdiğinde, çıktığında
veya kısa süre içinde girecek rotadaysa sesli ve görsel uyarı verilir.

## Özellikler

- Aynı anda 6 gözlem alanı, ayarlanabilir menzil, dönen radar tarama ışını
- Alana giriş / çıkış / yaklaşma uyarısı (tahmini giriş süresiyle)
- Mini radar ekranı (PPI), hız vektörleri, 3D küre / 2D harita / uydu görünümü
- Acil durum kodu (7500 / 7600 / 7700) algılama
- Uçak kartı: irtifa, hız, dikey hız, havayolu, irtifa ve hız geçmişi
- İzleme listesi ve gözlem defteri (CSV dışa aktarma)
- Gözlem alanı için hava durumu, görüş ve ışık koşulları
- Klavye kısayolları (`?` tuşu ile listeyi gör)

## Kurulum

```bash
git clone https://github.com/fur24kan41-ctrl/goksel-radar.git
cd göksel-radar
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
python goksel-radar.py
```

Tarayıcıda `http://localhost:5000` adresini aç.

## OpenSky kimlik bilgileri (isteğe bağlı)

Kimlik bilgisi olmadan anonim modda çalışır, ancak günlük API kredisi çok düşüktür.
Daha fazla kredi için [OpenSky Network](https://opensky-network.org) hesabından bir API istemcisi oluştur,
`credentials.example.json` dosyasını `credentials.json` olarak kopyala ve bilgilerini yaz.

**`credentials.json` dosyasını asla GitHub'a yükleme.** `.gitignore` bunu engeller.

## Ortam değişkenleri

| Değişken | Varsayılan | Açıklama |
|---|---|---|
| `PORT` | `5000` | Sunucu portu |
| `CACHE_TTL` | `8` | OpenSky yanıtının önbellekte tutulma süresi (sn) |

## Veri kaynakları ve atıflar

- Uçuş verisi: [OpenSky Network](https://opensky-network.org) (herkese açık sivil ADS-B verisi)
- Harita: [MapLibre GL JS](https://maplibre.org), [OpenFreeMap](https://openfreemap.org) / © OpenStreetMap katkıda bulunanlar
- Uydu görüntüsü: Esri World Imagery
- Hava durumu: [Open-Meteo](https://open-meteo.com)
- Konum arama: Nominatim (OpenStreetMap)

Bu proje yalnızca herkese açık sivil veriyi kullanır. Uçuş güvenliği veya operasyonel
kararlar için kullanılmamalıdır.
