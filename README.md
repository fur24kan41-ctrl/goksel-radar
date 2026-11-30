# GÖKSEL — Sivil Hava Sahası ve Spotter Radarı

Türkiye ve çevresindeki sivil hava trafiğini canlı izleyen, radar temalı bir web uygulaması. Haritada seçilen bölge gerçek bir radar gibi taranır; uçaklar alana girdiğinde, çıktığında veya kısa süre içinde girecek rotadaysa sesli ve görsel uyarı verilir.

## Özellikler

- Aynı anda 6 gözlem alanı, ayarlanabilir menzil ve dönen radar tarama ışını
- Alana giriş, çıkış ve yaklaşma uyarısı (tahmini giriş süresiyle)
- Mini radar ekranı (PPI), hız vektörleri, 3D küre / 2D harita / uydu görünümü
- Acil durum kodu (`7500` / `7600` / `7700`) algılama
- Uçak kartı: irtifa, hız, dikey hız, havayolu, irtifa ve hız geçmişi
- İzleme listesi ve gözlem defteri (CSV dışa aktarma)
- Gözlem alanı için hava durumu, görüş ve ışık koşulları
- Klavye kısayolları (`?` tuşu ile listeyi gör)

## Kurulum

```bash
git clone [https://github.com/fur24kan41-ctrl/goksel-radar.git](https://github.com/fur24kan41-ctrl/goksel-radar.git)
cd goksel-radar
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
python Göksel-Radar.py
