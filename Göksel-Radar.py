import os
import json
import time
import re
import threading
import requests
from flask import Flask, Response, jsonify, request

app = Flask(__name__)

# TÜRKİYE VE ÇEVRE HAVA SAHASI SINIRLARI (OpenSky Formatı)
LAMIN, LOMIN, LAMAX, LOMAX = 34.0, 24.0, 44.0, 46.0

# Sunucu tarafı önbellek: birden fazla sekme/kullanıcı açık olsa bile OpenSky'a
# en fazla CACHE_TTL saniyede bir istek gider (günlük kredi limitini korur).
CACHE_TTL = int(os.environ.get("CACHE_TTL", "8"))
CACHE = {"ts": 0.0, "payload": None, "backoff_until": 0.0}
CACHE_LOCK = threading.Lock()

# OPENSKY KİMLİK DOĞRULAMA YÖNETİCİSİ
TOKEN_CACHE = {"access_token": None, "expires_at": 0, "mode": "ANONİM"}


def get_opensky_headers():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    cred_path = os.path.join(base_dir, "credentials.json")

    if not os.path.exists(cred_path):
        TOKEN_CACHE["mode"] = "ANONİM (DOSYA YOK)"
        return {}

    now = time.time()
    if TOKEN_CACHE["access_token"] and now < TOKEN_CACHE["expires_at"] - 30:
        return {"Authorization": f"Bearer {TOKEN_CACHE['access_token']}"}

    try:
        with open(cred_path, "r", encoding="utf-8") as f:
            creds = json.load(f)

        client_id = creds.get("clientId") or creds.get("client_id")
        client_secret = creds.get("clientSecret") or creds.get("client_secret")

        if not client_id or not client_secret:
            TOKEN_CACHE["mode"] = "HATALI DOSYA"
            return {}

        token_url = "https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token"
        payload = {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        }
        res = requests.post(token_url, data=payload, timeout=10)
        if res.status_code == 200:
            token_data = res.json()
            TOKEN_CACHE["access_token"] = token_data.get("access_token")
            TOKEN_CACHE["expires_at"] = now + int(token_data.get("expires_in", 1800))
            TOKEN_CACHE["mode"] = "OAUTH2 AKTİF"
            return {"Authorization": f"Bearer {TOKEN_CACHE['access_token']}"}
        TOKEN_CACHE["mode"] = f"AUTH HATA ({res.status_code})"
        return {}
    except Exception:
        TOKEN_CACHE["mode"] = "DOSYA OKUMA HATASI"
        return {}


RADAR_HTML = r"""
<!DOCTYPE html>
<html lang="tr">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>GÖKSEL // SİVİL HAVA SAHASI RADARI</title>

    <link href="https://unpkg.com/maplibre-gl@5.24.0/dist/maplibre-gl.css" rel="stylesheet" />
    <script src="https://unpkg.com/maplibre-gl@5.24.0/dist/maplibre-gl.js"></script>

    <style>
        @import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;600;700&family=Rajdhani:wght@600;700&display=swap');

        :root { --cyan-rgb:0,229,255; --gold:#dfb15b; --cyan:#00e5ff; --red:#ff5252; --green:#00e676; --amber:#ffab40; --mute:#8b949e; --dim:#7d8590; }
        * { box-sizing: border-box; user-select: none; }
        body, html {
            margin: 0; padding: 0; width: 100%; height: 100%;
            background-color: #030407; color: #e6edf3;
            font-family: 'JetBrains Mono', monospace; overflow: hidden;
        }
        input, select, button { font-family: 'JetBrains Mono', monospace; }
        input[type=text] { user-select: text; }

        #map { position: absolute; inset: 0; z-index: 1; background: radial-gradient(circle at 50% 50%, #090e17 0%, #020305 100%); }
        #radar-canvas { position: absolute; inset: 0; z-index: 2; pointer-events: none; }
        .maplibregl-ctrl-attrib, .maplibregl-ctrl-logo { display: none !important; }

        .glass {
            background: rgba(13, 17, 23, 0.45);
            backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
            border: 1px solid rgba(255, 255, 255, 0.1);
            box-shadow: 0 8px 32px rgba(0, 0, 0, 0.45);
        }

        /* ÜST BAŞLIK */
        .top-header {
            position: absolute; top: 0; left: 0; width: 100%; height: 62px;
            background: linear-gradient(180deg, rgba(3,4,7,0.85) 0%, rgba(3,4,7,0.35) 70%, transparent 100%);
            z-index: 10; display: flex; justify-content: space-between; align-items: center;
            padding: 0 20px; pointer-events: none;
        }
        .brand-name {
            font-family: 'Rajdhani', sans-serif; font-size: 24px; font-weight: 700;
            color: var(--gold); letter-spacing: 6px; line-height: 1;
            text-shadow: 0 0 15px rgba(223, 177, 91, 0.35);
        }
        .brand-tagline { font-size: 9px; color: var(--mute); letter-spacing: 2px; margin-top: 3px; }
        .top-right-group { display: flex; align-items: center; gap: 10px; pointer-events: auto; }
        .sys-metrics { display: flex; align-items: center; gap: 14px; font-size: 10px; padding: 7px 14px; border-radius: 10px; }
        .m-zulu { color: var(--gold); font-weight: 700; }
        .m-lbl { color: var(--dim); }
        .m-live { color: var(--green); font-weight: 700; }
        .m-warn { color: var(--amber); font-weight: 700; }
        .m-cyan { color: var(--cyan); font-weight: 700; }

        .glass-btn {
            padding: 7px 14px; border-radius: 10px; font-size: 10px; font-weight: 600; cursor: pointer;
            letter-spacing: 0.5px; color: #e6edf3; transition: all 0.2s ease;
            background: rgba(255, 255, 255, 0.05); backdrop-filter: blur(12px);
            border: 1px solid rgba(255, 255, 255, 0.12);
        }
        .glass-btn:hover { background: rgba(255, 255, 255, 0.12); border-color: rgba(255, 255, 255, 0.28); transform: translateY(-1px); }
        .glass-btn.active { background: rgba(var(--cyan-rgb), 0.15); border-color: rgba(var(--cyan-rgb), 0.5); color: var(--cyan); box-shadow: 0 0 15px rgba(var(--cyan-rgb), 0.2); }
        .glass-btn.off { color: var(--mute); }

        /* SOL ARAÇ ÇUBUĞU */
        .left-toolbar { position: absolute; top: 76px; left: 16px; z-index: 11; display: flex; flex-direction: column; gap: 6px; padding: 8px; border-radius: 12px; }
        .tool-sep { height: 1px; background: rgba(255,255,255,0.1); margin: 2px 4px; }
        .tool-btn {
            position: relative; width: 36px; height: 36px; border-radius: 9px;
            border: 1px solid rgba(255, 255, 255, 0.08); background: rgba(255, 255, 255, 0.03);
            color: var(--mute); cursor: pointer; display: flex; align-items: center; justify-content: center; transition: all 0.2s;
        }
        .tool-btn:hover { color: #fff; background: rgba(255, 255, 255, 0.12); border-color: rgba(255, 255, 255, 0.25); }
        .tool-btn.active { color: var(--cyan); border-color: rgba(var(--cyan-rgb), 0.5); background: rgba(var(--cyan-rgb), 0.15); box-shadow: 0 0 12px rgba(var(--cyan-rgb), 0.2); }
        .tool-btn.spotter-active { color: var(--gold); border-color: rgba(223, 177, 91, 0.6); background: rgba(223, 177, 91, 0.18); box-shadow: 0 0 14px rgba(223, 177, 91, 0.25); }
        .tool-btn[data-tip]:hover::after {
            content: attr(data-tip); position: absolute; left: calc(100% + 12px); top: 50%; transform: translateY(-50%);
            white-space: nowrap; font-size: 10px; color: #e6edf3; padding: 6px 10px; border-radius: 8px; pointer-events: none;
            background: rgba(13,17,23,0.92); border: 1px solid rgba(255,255,255,0.14); z-index: 30;
        }
        .tool-btn.spin svg { animation: spin 0.8s linear infinite; }
        @keyframes spin { to { transform: rotate(360deg); } }

        /* SAĞ PANEL */
        .intel-drawer {
            position: absolute; top: 76px; right: 16px; width: 352px; max-height: calc(100vh - 76px - 44px);
            display: flex; flex-direction: column; border-radius: 12px; z-index: 10; transition: all 0.25s ease;
        }
        .intel-drawer.hidden { opacity: 0; pointer-events: none; transform: translateX(15px); }
        .intel-drawer.alarm-active { border-color: rgba(255, 82, 82, 0.75); box-shadow: 0 0 28px rgba(255, 82, 82, 0.35); }
        .tabs { display: flex; gap: 4px; padding: 8px 8px 0; }
        .tab {
            flex: 1; position: relative; background: transparent; border: 1px solid transparent; color: var(--mute);
            font-size: 9px; font-weight: 700; padding: 7px 2px; border-radius: 8px; cursor: pointer; transition: all .2s;
        }
        .tab:hover { color: #fff; background: rgba(255,255,255,0.06); }
        .tab.active { background: rgba(var(--cyan-rgb), 0.14); border-color: rgba(var(--cyan-rgb), 0.4); color: var(--cyan); }
        .tab .bd { position: absolute; top: -4px; right: -2px; background: var(--red); color: #fff; border-radius: 8px; font-size: 8px; padding: 1px 4px; display: none; }
        .tab-body { display: none; padding: 12px; overflow-y: auto; }
        .tab-body.active { display: block; }
        .tab-body::-webkit-scrollbar { width: 5px; }
        .tab-body::-webkit-scrollbar-thumb { background: rgba(255,255,255,0.18); border-radius: 3px; }

        .search-row { display: flex; gap: 6px; margin-bottom: 10px; }
        .search-box {
            flex: 1; background: rgba(0, 0, 0, 0.35); border: 1px solid rgba(255, 255, 255, 0.12);
            color: #fff; padding: 7px 10px; font-size: 10.5px; border-radius: 8px; outline: none; min-width: 0;
        }
        .search-box:focus { border-color: var(--cyan); }
        .search-go {
            background: rgba(var(--cyan-rgb), 0.15); border: 1px solid rgba(var(--cyan-rgb), 0.45); color: var(--cyan);
            padding: 0 12px; font-size: 10px; font-weight: 700; border-radius: 8px; cursor: pointer; transition: all 0.2s;
        }
        .search-go:hover { background: var(--cyan); color: #000; }
        #search-result { display: none; margin: -4px 0 10px; font-size: 9.5px; color: var(--mute); }
        #search-result.show { display: flex; justify-content: space-between; align-items: center; gap: 8px; }

        .sec-hdr {
            font-size: 10px; font-weight: 700; color: var(--cyan); letter-spacing: 1px;
            border-bottom: 1px solid rgba(255, 255, 255, 0.08); padding-bottom: 6px; margin: 12px 0 8px;
            display: flex; justify-content: space-between; align-items: center;
        }
        .sec-hdr.first { margin-top: 0; }
        .sec-hdr .gold { color: var(--gold); }
        .mini-action-btn {
            background: rgba(255, 255, 255, 0.06); border: 1px solid rgba(255, 255, 255, 0.12); color: #c9d1d9;
            font-size: 9.5px; padding: 5px 8px; border-radius: 6px; cursor: pointer; transition: all 0.2s; white-space: nowrap;
        }
        .mini-action-btn:hover { background: rgba(var(--cyan-rgb), 0.16); border-color: rgba(var(--cyan-rgb), 0.5); color: var(--cyan); }
        .mini-action-btn.danger:hover { background: rgba(255, 82, 82, 0.2); border-color: rgba(255, 82, 82, 0.5); color: #ff8a80; }
        .mini-action-btn.on { background: rgba(223,177,91,0.18); border-color: rgba(223,177,91,0.55); color: var(--gold); }

        /* ALAN KARTLARI */
        .zone-card { background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08); border-radius: 8px; padding: 10px; margin-bottom: 8px; cursor: pointer; transition: border-color .2s; }
        .zone-card.active { border-color: rgba(223,177,91,0.6); box-shadow: inset 0 0 0 1px rgba(223,177,91,0.15); }
        .zone-card.alarm { border-color: rgba(255,82,82,0.7); }
        .zc-top { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
        .zc-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--cyan); box-shadow: 0 0 8px var(--cyan); flex: none; }
        .zone-card.alarm .zc-dot { background: var(--red); box-shadow: 0 0 8px var(--red); }
        .zone-card.paused .zc-dot { background: var(--mute); box-shadow: none; }
        .zc-name { flex: 1; min-width: 0; background: transparent; border: 1px solid transparent; color: var(--gold); font-weight: 700; font-size: 11px; padding: 3px 5px; border-radius: 5px; outline: none; }
        .zc-name:hover, .zc-name:focus { border-color: rgba(255,255,255,0.2); background: rgba(0,0,0,0.3); }
        .zc-count { font-size: 10px; font-weight: 700; color: var(--cyan); }
        .zone-card.alarm .zc-count { color: var(--red); }
        .zc-row { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
        .zc-km { font-size: 10px; color: #fff; font-weight: 700; width: 52px; text-align: right; }
        .zc-btns { display: flex; gap: 6px; }
        .zc-btns .mini-action-btn { flex: 1; }
        input[type=range] { flex: 1; accent-color: var(--cyan); height: 4px; cursor: pointer; }

        .seg { display: flex; gap: 4px; }
        .seg button { flex: 1; }
        .radius-select, .set-select {
            background: rgba(0, 0, 0, 0.45); border: 1px solid rgba(255, 255, 255, 0.12); color: #e6edf3;
            font-size: 10px; padding: 5px 8px; border-radius: 6px; outline: none; cursor: pointer;
        }
        .row-between { display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: 10px; color: var(--mute); margin-bottom: 8px; }

        .empty { font-size: 10px; color: var(--mute); line-height: 1.6; text-align: center; padding: 10px 6px; }
        .empty strong.g { color: var(--gold); } .empty strong.c { color: var(--cyan); }

        /* LİSTE SATIRLARI */
        .ac-row {
            display: grid; grid-template-columns: 10px 1fr auto auto; gap: 8px; align-items: center;
            font-size: 10px; padding: 6px 4px; border-bottom: 1px solid rgba(255,255,255,0.04); cursor: pointer; border-radius: 5px;
        }
        .ac-row:hover { background: rgba(255,255,255,0.06); }
        .ac-row .dotc { width: 7px; height: 7px; border-radius: 50%; }
        .ac-row b { color: #fff; } .ac-row i { color: var(--mute); font-style: normal; font-size: 9px; margin-left: 6px; }
        .ac-row .r1 { color: var(--cyan); } .ac-row .r2 { color: #c9d1d9; min-width: 52px; text-align: right; }
        .ac-row.appr .r1 { color: var(--amber); }
        .chips { display: flex; flex-wrap: wrap; gap: 5px; margin-bottom: 8px; }
        .ev-row { font-size: 10px; display: grid; grid-template-columns: 62px 1fr; gap: 8px; padding: 6px 0; border-bottom: 1px solid rgba(255,255,255,0.05); line-height: 1.45; }
        .ev-row .tm { color: var(--dim); }
        .ev-enter { color: #ff8a80; } .ev-exit { color: var(--cyan); } .ev-approach { color: var(--amber); } .ev-emerg { color: var(--red); font-weight: 700; } .ev-info { color: var(--gold); }

        .t-row { display: flex; justify-content: space-between; gap: 10px; font-size: 10.5px; padding: 5px 0; border-bottom: 1px solid rgba(255, 255, 255, 0.04); }
        .t-row span:first-child { color: var(--mute); }
        .t-row span:last-child { color: #fff; font-weight: 700; text-align: right; }

        .set-row { display: flex; justify-content: space-between; align-items: center; gap: 10px; font-size: 10.5px; padding: 8px 0; border-bottom: 1px solid rgba(255,255,255,0.05); }
        .set-row small { display: block; color: var(--dim); font-size: 9px; margin-top: 2px; }
        .sw { position: relative; width: 32px; height: 18px; flex: none; }
        .sw input { display: none; }
        .sw span { position: absolute; inset: 0; background: rgba(255,255,255,0.12); border-radius: 10px; cursor: pointer; transition: .2s; }
        .sw span::after { content: ''; position: absolute; left: 2px; top: 2px; width: 14px; height: 14px; border-radius: 50%; background: #c9d1d9; transition: .2s; }
        .sw input:checked + span { background: rgba(0,229,255,0.35); }
        .sw input:checked + span::after { transform: translateX(14px); background: var(--cyan); }

        /* SEÇİLİ UÇAK KARTI */
        .ac-card { width: 100%; border-radius: 12px; padding: 12px; }
        .ac-card.hidden { display: none; }
        .ac-head { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 8px; }
        .ac-call { font-family: 'Rajdhani', sans-serif; font-size: 22px; font-weight: 700; color: var(--gold); letter-spacing: 2px; line-height: 1; }
        .ac-sub { font-size: 9px; color: var(--mute); margin-top: 4px; }
        .ac-btns { display: flex; gap: 6px; margin-top: 10px; }
        .ac-btns .mini-action-btn { flex: 1; }

        /* ACİL DURUM VE BİLDİRİMLER */
        #emerg-banner {
            position: absolute; top: 72px; left: 50%; transform: translateX(-50%); z-index: 21; display: none;
            padding: 9px 18px; border-radius: 10px; font-size: 11px; font-weight: 700; color: #fff;
            background: rgba(255,82,82,0.25); border: 1px solid var(--red); animation: blink 1s infinite; cursor: pointer;
        }
        #emerg-banner.show { display: block; }
        @keyframes blink { 50% { background: rgba(255,82,82,0.55); } }
        .toasts { position: absolute; bottom: 48px; left: 50%; transform: translateX(-50%); z-index: 20; display: flex; flex-direction: column; gap: 6px; align-items: center; pointer-events: none; }
        .toast {
            max-width: 520px; font-size: 10.5px; padding: 9px 14px; border-radius: 9px; border-left: 3px solid var(--gold);
            background: rgba(13,17,23,0.88); border-top: 1px solid rgba(255,255,255,0.1); border-right: 1px solid rgba(255,255,255,0.1); border-bottom: 1px solid rgba(255,255,255,0.1);
            animation: tin .25s ease; box-shadow: 0 6px 24px rgba(0,0,0,0.5);
        }
        .toast.t-enter { border-left-color: var(--red); } .toast.t-exit { border-left-color: var(--cyan); }
        .toast.t-approach { border-left-color: var(--amber); } .toast.t-emerg { border-left-color: var(--red); background: rgba(80,10,10,0.9); }
        @keyframes tin { from { opacity: 0; transform: translateY(8px); } }

        /* SOL ALT */
        .bottom-left-hud { position: absolute; bottom: 38px; left: 16px; z-index: 10; display: flex; flex-direction: column; gap: 6px; }
        .view-pill-group { display: inline-flex; align-items: center; gap: 4px; padding: 4px; border-radius: 10px; width: fit-content; }
        .v-btn { background: transparent; border: 1px solid transparent; color: var(--mute); padding: 5px 10px; font-size: 9.5px; font-weight: 700; border-radius: 7px; cursor: pointer; transition: all 0.2s; }
        .v-btn:hover { color: #fff; background: rgba(255, 255, 255, 0.06); }
        .v-btn.active { background: rgba(var(--cyan-rgb), 0.16); border-color: rgba(var(--cyan-rgb), 0.45); color: var(--cyan); }
        .v-sep { width: 1px; height: 14px; background: rgba(255, 255, 255, 0.12); margin: 0 2px; }
        .coord-readout { font-size: 9.5px; color: var(--dim); letter-spacing: 0.5px; }
        .val-cyan { color: var(--cyan); } .val-gold { color: var(--gold); }
        .legend { display: flex; gap: 10px; font-size: 9px; color: var(--mute); }
        .legend i { display: inline-block; width: 7px; height: 7px; border-radius: 50%; margin-right: 4px; }

        .bottom-right-nav { position: absolute; bottom: 38px; right: 16px; z-index: 10; display: flex; flex-direction: column; gap: 4px; padding: 5px; border-radius: 10px; }
        .nav-mini-btn { background: transparent; border: none; color: #c9d1d9; font-size: 15px; cursor: pointer; width: 28px; height: 28px; display: flex; align-items: center; justify-content: center; border-radius: 7px; transition: all 0.2s; }
        .nav-mini-btn:hover { color: var(--cyan); background: rgba(255, 255, 255, 0.1); }

        .bottom-bar {
            position: absolute; bottom: 0; left: 0; width: 100%; height: 28px; background: rgba(4, 5, 8, 0.75); backdrop-filter: blur(10px);
            border-top: 1px solid rgba(255, 255, 255, 0.08); z-index: 12; display: flex; align-items: center; justify-content: space-between;
            padding: 0 16px; font-size: 9.5px; color: var(--mute); gap: 16px;
        }
        .b-feed { color: #c9d1d9; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
        .b-feed.alarm { color: #ff8a80; } .b-feed.appr { color: var(--amber); }
        .b-right { display: flex; align-items: center; gap: 14px; white-space: nowrap; }
        .b-online { color: var(--green); font-weight: 700; } .b-online.bad { color: var(--red); }

        /* HARİTA ÜZERİ ÖĞELER */
        .aircraft-marker { position: absolute; top: 0; left: 0; width: 20px; height: 20px; display: flex; align-items: center; justify-content: center; cursor: pointer; }
        .aircraft-marker.sel { z-index: 5; }
        .aircraft-marker.sel::before { content: ''; position: absolute; inset: -7px; border: 1.5px solid var(--gold); border-radius: 50%; animation: selp 1.6s ease-out infinite; }
        @keyframes selp { from { transform: scale(.7); opacity: 1; } to { transform: scale(1.3); opacity: 0; } }
        .ac-label { position: absolute; left: 20px; top: 3px; font-size: 9px; color: #c9d1d9; text-shadow: 0 0 4px #000, 0 0 4px #000; display: none; white-space: nowrap; pointer-events: none; }
        body.show-labels .ac-label { display: block; }
        .zone-pin { width: 14px; height: 14px; border-radius: 50%; background: var(--cyan); border: 2px solid #fff; box-shadow: 0 0 14px var(--cyan); cursor: grab; }
        .zone-pin.alarm { background: var(--red); box-shadow: 0 0 14px var(--red); }
        .zone-pin.paused { background: var(--mute); box-shadow: none; }
        .ruler-pt { width: 9px; height: 9px; border-radius: 50%; background: var(--gold); border: 2px solid #fff; }
        .ruler-lbl { font-size: 10px; font-weight: 700; color: var(--gold); background: rgba(13,17,23,0.9); border: 1px solid rgba(223,177,91,0.5); padding: 3px 7px; border-radius: 6px; white-space: nowrap; }
        .apt { display: flex; flex-direction: column; align-items: center; cursor: pointer; }
        .apt b { width: 9px; height: 9px; background: #d1b3ff; transform: rotate(45deg); border: 1px solid #fff; }
        .apt span { font-size: 8.5px; color: #d1b3ff; margin-top: 3px; text-shadow: 0 0 4px #000, 0 0 4px #000; }
        .maplibregl-popup-content { background: rgba(13,17,23,0.94); color: #e6edf3; border: 1px solid rgba(255,255,255,0.14); border-radius: 10px; font-size: 10.5px; padding: 10px 12px; font-family: 'JetBrains Mono', monospace; }
        .maplibregl-popup-anchor-bottom .maplibregl-popup-tip { border-top-color: rgba(13,17,23,0.94); }
        .maplibregl-popup-anchor-top .maplibregl-popup-tip { border-bottom-color: rgba(13,17,23,0.94); }
        .pp-title { color: var(--gold); font-weight: 700; margin-bottom: 6px; } .pp-btns { display: flex; gap: 6px; margin-top: 8px; }

        /* YARDIM */
        #help-modal { position: absolute; inset: 0; z-index: 40; background: rgba(3,4,7,0.7); backdrop-filter: blur(6px); display: none; align-items: center; justify-content: center; }
        #help-modal.show { display: flex; }
        .help-box { width: min(760px, 92vw); max-height: 86vh; overflow-y: auto; border-radius: 14px; padding: 22px 26px; background: rgba(13,17,23,0.92); }
        .help-box h2 { font-family: 'Rajdhani', sans-serif; color: var(--gold); letter-spacing: 4px; margin: 0 0 4px; font-size: 22px; }
        .help-box p { font-size: 10.5px; color: #aab4be; line-height: 1.65; margin: 6px 0 14px; }
        .help-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 4px 28px; }
        .help-grid div { display: flex; justify-content: space-between; gap: 10px; font-size: 10.5px; padding: 5px 0; border-bottom: 1px solid rgba(255,255,255,0.06); }
        kbd { background: rgba(255,255,255,0.1); border: 1px solid rgba(255,255,255,0.2); border-radius: 5px; padding: 1px 7px; font-size: 10px; color: var(--cyan); font-family: inherit; }


        /* WIDGET SÜTUNU */
        .widgets { position: absolute; top: 76px; left: 72px; z-index: 10; width: 278px; max-height: calc(100vh - 76px - 168px); overflow-y: auto; display: flex; flex-direction: column; gap: 10px; pointer-events: none; scrollbar-width: none; }
        .widgets::-webkit-scrollbar { display: none; }
        .widgets > * { pointer-events: auto; flex: none; }
        .widgets.off { display: none; }
        .wdg { border-radius: 12px; padding: 10px 12px; }
        .wdg-h { display: flex; justify-content: space-between; align-items: center; font-size: 10px; font-weight: 700; color: var(--cyan); letter-spacing: 1px; cursor: pointer; }
        .wdg-h .gold { color: var(--gold); }
        .wdg-b { margin-top: 8px; }
        .wdg.col .wdg-b { display: none; }
        #scope { display: block; margin: 0 auto; }
        .bar-row { display: grid; grid-template-columns: 74px 1fr 28px; gap: 6px; align-items: center; font-size: 9.5px; color: var(--mute); margin: 4px 0; }
        .bar-row .bar { height: 6px; background: rgba(255,255,255,0.07); border-radius: 3px; overflow: hidden; }
        .bar-row .bar i { display: block; height: 100%; border-radius: 3px; }
        .bar-row b { color: #fff; text-align: right; }
        .spark { width: 100%; height: 34px; display: block; }
        .sp-lbl { display: flex; justify-content: space-between; font-size: 9px; color: var(--dim); margin-top: 8px; }
        .wx-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; }
        .wx-cell { background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.07); border-radius: 8px; padding: 6px 8px; font-size: 9px; color: var(--mute); }
        .wx-cell b { display: block; font-size: 11.5px; color: #fff; margin-top: 2px; }
        #vignette { position: absolute; inset: 0; z-index: 9; pointer-events: none; opacity: 0; transition: opacity .4s; }
        #vignette.on { opacity: 1; animation: vig 1.4s ease-in-out infinite; }
        @keyframes vig { 0%,100% { box-shadow: inset 0 0 70px rgba(255,82,82,0.12); } 50% { box-shadow: inset 0 0 130px rgba(255,82,82,0.34); } }
        .aircraft-marker.watch::after { content: '★'; position: absolute; top: -9px; right: -7px; font-size: 10px; color: #d1b3ff; text-shadow: 0 0 5px #000; }
        .ev-watch { color: #d1b3ff; } .toast.t-watch { border-left-color: #d1b3ff; }
        .chip-x { display: inline-flex; align-items: center; gap: 6px; font-size: 9.5px; padding: 4px 8px; border-radius: 12px; background: rgba(209,179,255,0.12); border: 1px solid rgba(209,179,255,0.4); color: #d1b3ff; }
        .chip-x button { background: none; border: none; color: inherit; cursor: pointer; padding: 0; font-size: 11px; }
        .note-row { border-bottom: 1px solid rgba(255,255,255,0.05); padding: 8px 0; font-size: 10px; line-height: 1.55; }
        .note-row .nh { display: flex; justify-content: space-between; align-items: center; color: var(--dim); font-size: 9px; margin-bottom: 3px; }
        .note-row b { color: var(--gold); }
        .city-chips { display: flex; flex-wrap: wrap; gap: 5px; margin-bottom: 10px; }
        .scalebar { display: flex; align-items: center; gap: 8px; font-size: 9px; color: var(--dim); }
        #sb-line { height: 5px; border: 1.5px solid #c9d1d9; border-top: none; }
        .ac-btns.two .mini-action-btn { font-size: 9px; padding: 5px 4px; }

        /* UÇAK FOTOĞRAFI VE YENİ MODLAR */
        .ac-photo { display: none; margin: 0 0 8px; border-radius: 9px; overflow: hidden; border: 1px solid rgba(255, 255, 255, .1); }
        .ac-photo img { display: block; width: 100%; max-height: 150px; object-fit: cover; }
        .ph-credit { font-size: 8.5px; color: var(--dim); padding: 4px 6px; background: rgba(0, 0, 0, .35); }
        body.cinema .top-header, body.cinema .left-toolbar, body.cinema .widgets, body.cinema .intel-drawer,
        body.cinema .bottom-left-hud, body.cinema .bottom-right-nav, body.cinema .bottom-bar { opacity: 0 !important; pointer-events: none !important; transition: opacity .5s ease; }
        body.intro-run .toasts, body.intro-run #emerg-banner { opacity: 0 !important; }
        .ac-card .ac-btns { margin: 0 0 6px; }
        .iw-hello { font-size: 11px; letter-spacing: 6px; color: var(--cyan); margin-bottom: 8px; opacity: .85; }
        @media (max-height: 1000px) {
            .left-toolbar { flex-wrap: wrap; max-height: calc(100vh - 92px); align-content: flex-start; }
            .widgets { left: 124px; }
            .bottom-left-hud { left: 124px; }
        }

        /* AÇILIŞ ANİMASYONU */
        #intro { position: fixed; inset: 0; z-index: 100; cursor: pointer; transition: opacity 1.1s ease; }
        #intro.out { opacity: 0; pointer-events: none; }
        #intro-canvas { position: absolute; inset: 0; width: 100%; height: 100%; display: block; }
        .intro-welcome {
            position: absolute; left: 0; width: 100%; bottom: 3vh; text-align: center; pointer-events: none;
            opacity: 0; transform: translateY(26px);
            transition: opacity 2.6s ease, transform 3s cubic-bezier(.2, .7, .2, 1);
        }
        .intro-welcome.show { opacity: 1; transform: none; }
        .iw-title {
            font-family: 'Rajdhani', sans-serif; font-weight: 700; font-size: clamp(26px, 4.2vw, 46px);
            color: var(--gold); letter-spacing: .2em; padding-left: .2em; text-shadow: 0 0 22px rgba(223, 177, 91, .45);
            transition: letter-spacing 3.4s cubic-bezier(.2, .7, .2, 1), padding-left 3.4s cubic-bezier(.2, .7, .2, 1);
        }
        .intro-welcome.show .iw-title { letter-spacing: .5em; padding-left: .5em; }
        .iw-sub { font-size: 10px; color: var(--mute); letter-spacing: 3px; margin-top: 8px; }
        .iw-bar { width: 190px; height: 2px; background: rgba(255, 255, 255, .1); margin: 16px auto 0; border-radius: 2px; overflow: hidden; }
        .iw-bar i { display: block; height: 100%; width: 0; background: var(--gold); box-shadow: 0 0 8px var(--gold); }
        #intro-skip {
            position: absolute; right: 22px; bottom: 18px; padding: 7px 14px; border-radius: 10px; font-size: 10px; font-weight: 600; letter-spacing: 1px;
            color: #c9d1d9; cursor: pointer; background: rgba(255, 255, 255, .05); border: 1px solid rgba(255, 255, 255, .14);
        }
        #intro-skip:hover { background: rgba(255, 255, 255, .13); color: #fff; }

        /* PANELLERİN SIRAYLA AÇILMASI */
        .rv-wait { opacity: 0 !important; pointer-events: none !important; }
        .rv-in { animation: rvIn 1.2s cubic-bezier(.2, .7, .2, 1) both; }
        .left-toolbar.rv-in > * { animation: rvIn .7s cubic-bezier(.2, .7, .2, 1) both; animation-delay: calc(var(--i, 0) * 75ms + 250ms); }
        @keyframes rvIn { from { opacity: 0; transform: translateY(16px) scale(.96); filter: blur(4px); } to { opacity: 1; transform: none; filter: none; } }

        @media (max-width: 820px) {
            .sys-metrics { display: none; }
            .intel-drawer { width: calc(100vw - 32px); }
            .widgets { left: 16px; width: calc(100vw - 32px); } .w-extra { display: none; }
            .bottom-left-hud .coord-readout, .legend { display: none; }
        }
        @media (prefers-reduced-motion: reduce) { * { animation: none !important; transition: none !important; } }
    </style>
</head>
<body>

    <!-- ÜST BAŞLIK -->
    <div class="top-header">
        <div class="brand-box">
            <div class="brand-name">G Ö K S E L</div>
            <div class="brand-tagline">SİVİL HAVA SAHASI VE SPOTTER RADARI</div>
        </div>
        <div class="top-right-group">
            <div class="sys-metrics glass">
                <span class="m-zulu">UTC <span id="zulu-clock">00:00:00</span></span>
                <span class="m-cyan">TSİ <span id="trt-clock">00:00:00</span></span>
                <span><span class="m-lbl">DURUM:</span> <span id="alarm-hud" class="m-live">SAKİN</span></span>
                <span><span class="m-lbl">HAVA ARACI:</span> <span id="entity-count" class="m-cyan">0</span></span>
                <span><span class="m-lbl">ALANDA:</span> <span id="inzone-count" class="m-cyan">0</span></span>
                <span><span class="m-lbl">BAĞLANTI:</span> <span id="auth-status" class="m-live">HAZIR</span></span>
            </div>
            <button id="btn-mute" class="glass-btn active" data-act="mute" title="Alarm sesi (M)">SES: AÇIK</button>
            <button id="btn-panel-toggle" class="glass-btn active" data-act="panel" title="Paneli aç/kapat (P)">RADAR PANELİ</button>
        </div>
    </div>

    <!-- SOL ARAÇ ÇUBUĞU -->
    <div class="left-toolbar glass">
        <button id="btn-spotter-mode" class="tool-btn" data-act="spotter" data-tip="Spotter alanı kur — haritaya tıkla  [S]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="3"/><line x1="12" y1="1" x2="12" y2="4"/><line x1="12" y1="20" x2="12" y2="23"/><line x1="1" y1="12" x2="4" y2="12"/><line x1="20" y1="12" x2="23" y2="12"/></svg>
        </button>
        <button id="btn-ruler" class="tool-btn" data-act="ruler" data-tip="Mesafe ve yön ölç — iki nokta seç  [O]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 17L17 3l4 4L7 21z"/><path d="M7 13l2 2M10 10l2 2M13 7l2 2"/></svg>
        </button>
        <button class="tool-btn" data-act="locate" data-tip="Konumuma alan kur  [G]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22s7-6.5 7-12a7 7 0 1 0-14 0c0 5.5 7 12 7 12z"/><circle cx="12" cy="10" r="2.5"/></svg>
        </button>
        <div class="tool-sep"></div>
        <button class="tool-btn" data-act="center" data-tip="Türkiye hava sahasına odaklan  [R]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="3 11 22 2 13 21 11 13 3 11"/></svg>
        </button>
        <button id="btn-terminator" class="tool-btn" data-act="terminator" data-tip="Gece / gündüz sınırı  [T]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>
        </button>
        <button id="btn-labels" class="tool-btn" data-act="labels" data-tip="Çağrı kodu etiketleri  [L]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 7h16M4 12h10M4 17h13"/></svg>
        </button>
        <button id="btn-trails" class="tool-btn" data-act="trails" data-tip="Tüm uçakların izleri  [I]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 18c5 0 4-12 9-12s4 12 9 12"/></svg>
        </button>
        <button id="btn-airports" class="tool-btn" data-act="airports" data-tip="Havalimanlarını göster  [A]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="4" y="14" width="16" height="6"/><path d="M8 14V8h8v6M12 8V3"/></svg>
        </button>
        <button id="btn-vectors" class="tool-btn" data-act="vectors" data-tip="Hız vektörleri (1 dk ilerisi)  [V]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="6" cy="18" r="2"/><path d="M7.5 16.5L19 5M19 5h-6M19 5v6"/></svg>
        </button>
        <button id="btn-heat" class="tool-btn" data-act="heat" data-tip="Trafik yoğunluk ısı haritası  [H]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 3c1 4 5 5 5 10a5 5 0 0 1-10 0c0-2 1-3 2-4 0 2 1 3 2 3 0-3-1-5 1-9z"/></svg>
        </button>
        <button id="btn-tour" class="tool-btn" data-act="tour" data-tip="Oto gezi: uçaktan uçağa geç  [E]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><polygon points="10 8 16 12 10 16" fill="currentColor"/></svg>
        </button>
        <button id="btn-cinema" class="tool-btn" data-act="cinema" data-tip="Sinematik mod: arayüzü gizle  [C]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="5" width="18" height="12" rx="1.5"/><path d="M8 21h8M12 17v4"/></svg>
        </button>
        <button id="btn-widgets" class="tool-btn" data-act="widgets" data-tip="Yan widget'ları göster / gizle  [W]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="8" height="8" rx="1"/><rect x="13" y="3" width="8" height="8" rx="1"/><rect x="3" y="13" width="8" height="8" rx="1"/><rect x="13" y="13" width="8" height="8" rx="1"/></svg>
        </button>
        <div class="tool-sep"></div>
        <button id="btn-pause" class="tool-btn" data-act="pause" data-tip="Canlı akışı duraklat / sürdür  [Boşluk]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="5" width="4" height="14"/><rect x="14" y="5" width="4" height="14"/></svg>
        </button>
        <button id="btn-refresh" class="tool-btn" data-act="refresh" data-tip="Verileri şimdi yenile  [Y]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>
        </button>
        <button class="tool-btn" data-act="clear" data-tip="İzleri ve ölçümü temizle  [X]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>
        </button>
        <button class="tool-btn" data-act="full" data-tip="Tam ekran  [F]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></svg>
        </button>
        <button class="tool-btn" data-act="help" data-tip="Yardım ve kısayollar  [?]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.7.4-1 1-1 1.7M12 17h.01"/></svg>
        </button>
    </div>

    <!-- WIDGET SÜTUNU -->
    <div class="widgets" id="widgets">
    <div class="ac-card glass hidden" id="ac-card">
        <div class="ac-head">
            <div><div class="ac-call" id="c-call">—</div><div class="ac-sub" id="c-sub"></div></div>
            <button class="mini-action-btn danger" data-act="deselect" title="Seçimi kaldır (Esc)">✕</button>
        </div>
        <div class="ac-btns">
            <button class="mini-action-btn" id="btn-follow" data-act="follow">TAKİP ET</button>
            <button class="mini-action-btn" data-act="zoneHere">ALAN KUR</button>
            <button class="mini-action-btn" id="btn-watch" data-act="watch">★ İZLE</button>
        </div>
        <div class="ac-btns two">
            <button class="mini-action-btn" data-act="note">DEFTERE EKLE</button>
            <button class="mini-action-btn" data-act="fr24">DETAY</button>
            <button class="mini-action-btn" data-act="photo">FOTOĞRAF</button>
            <button class="mini-action-btn" data-act="copy">KOPYALA</button>
        </div>
        <div class="ac-photo" id="c-photo"></div>
        <div class="t-row"><span>MODEL</span><span id="c-model">—</span></div>
        <div class="t-row"><span>TESCİL</span><span id="c-reg">—</span></div>
        <div class="t-row"><span>İŞLETMECİ</span><span id="c-opr">—</span></div>
        <div class="t-row"><span>ROTA</span><span id="c-route">—</span></div>
        <div class="t-row"><span>VARIŞA KALAN</span><span id="c-dest">—</span></div>
        <div class="t-row"><span>HAVAYOLU</span><span id="c-air">—</span></div>
        <div class="t-row"><span>ICAO24 KODU</span><span id="c-icao">—</span></div>
        <div class="t-row"><span>MENŞEİ ÜLKE</span><span id="c-country" style="color:#d1b3ff;">—</span></div>
        <div class="t-row"><span>SINIF</span><span id="c-cat">—</span></div>
        <div class="t-row"><span>İRTİFA</span><span id="c-alt">—</span></div>
        <div class="t-row"><span>HIZ</span><span id="c-spd">—</span></div>
        <div class="t-row"><span>BAŞ AÇISI</span><span id="c-hdg">—</span></div>
        <div class="t-row"><span>DİKEY HIZ</span><span id="c-vr">—</span></div>
        <div class="t-row"><span>SQUAWK</span><span id="c-sq">—</span></div>
        <div class="t-row"><span>KONUM</span><span id="c-pos">—</span></div>
        <div class="t-row"><span>ALANA UZAKLIK</span><span id="c-zone" style="color:var(--cyan);">Alan seçilmedi</span></div>
        <div class="t-row"><span>TAHMİNİ GİRİŞ</span><span id="c-eta">—</span></div>
        <div class="sp-lbl"><span>İRTİFA GEÇMİŞİ</span><span id="c-sp-a-v"></span></div><div id="c-sp-alt"></div>
        <div class="sp-lbl"><span>HIZ GEÇMİŞİ</span><span id="c-sp-s-v"></span></div><div id="c-sp-spd"></div>
    </div>

    <div class="wdg glass w-extra" data-w="scope">
        <div class="wdg-h" data-act="wToggle" data-w="scope"><span>RADAR EKRANI (PPI)</span><span class="gold" id="scope-title">—</span></div>
        <div class="wdg-b"><canvas id="scope" width="244" height="244"></canvas></div>
    </div>
    <div class="wdg glass w-extra" data-w="wx">
        <div class="wdg-h" data-act="wToggle" data-w="wx"><span>GÖZLEM KOŞULLARI</span><span class="gold" id="wx-title">—</span></div>
        <div class="wdg-b" id="wx-body"></div>
    </div>
    <div class="wdg glass w-extra" data-w="stats">
        <div class="wdg-h" data-act="wToggle" data-w="stats"><span>HAVA SAHASI İSTATİSTİĞİ</span><span class="gold" id="st-title">—</span></div>
        <div class="wdg-b" id="st-body"></div>
    </div>
    </div>

    <!-- SAĞ PANEL -->
    <div class="intel-drawer glass" id="main-panel">
        <div class="tabs">
            <button class="tab active" data-act="tab" data-tab="radar">RADAR</button>
            <button class="tab" data-act="tab" data-tab="ac">UÇAKLAR<span class="bd" id="bd-ac"></span></button>
            <button class="tab" data-act="tab" data-tab="log">OLAYLAR<span class="bd" id="bd-log"></span></button>
            <button class="tab" data-act="tab" data-tab="note">DEFTER</button>
            <button class="tab" data-act="tab" data-tab="set">AYAR</button>
        </div>

        <!-- RADAR SEKMESİ -->
        <div class="tab-body active" id="tab-radar">
            <div class="search-row">
                <input type="text" id="search-input" class="search-box" placeholder="Şehir, çağrı kodu veya ICAO24 ara...">
                <button class="search-go" data-act="search">ARA</button>
            </div>
            <div id="search-result"><span id="sr-text"></span><button class="mini-action-btn" data-act="searchZone">ALAN KUR</button></div>

            <div class="sec-hdr first"><span>HIZLI KONUMLAR</span></div>
            <div class="city-chips" id="city-chips"></div>

            <div class="sec-hdr"><span>GÖZLEM ALANLARI</span><button class="mini-action-btn on" data-act="spotter">+ YENİ ALAN</button></div>
            <div class="row-between">
                <span>Yeni alan menzili</span>
                <select id="radius-select" class="radius-select" data-set="defaultRadius">
                    <option value="5">5 KM</option><option value="10">10 KM</option><option value="15">15 KM</option>
                    <option value="25">25 KM</option><option value="40">40 KM</option><option value="60">60 KM</option>
                    <option value="100">100 KM</option>
                </select>
            </div>
            <div id="zone-list"></div>

            <div class="row-between"><span>Tarama hızı</span>
                <div class="seg">
                    <button class="mini-action-btn" data-act="sweep" data-v="slow">YAVAŞ</button>
                    <button class="mini-action-btn" data-act="sweep" data-v="normal">NORMAL</button>
                    <button class="mini-action-btn" data-act="sweep" data-v="fast">HIZLI</button>
                </div>
            </div>

            <div class="sec-hdr"><span>ALAN İÇİNDEKİLER</span><span class="gold" id="zone-contact-title">—</span></div>
            <div id="zone-contacts"><div class="empty">Alan seçildiğinde içindeki uçaklar burada listelenir.</div></div>
            <div class="sec-hdr"><span>YAKLAŞANLAR</span><span class="gold" id="zone-appr-title">—</span></div>
            <div id="zone-appr"><div class="empty">Alana giriş rotasındaki uçaklar burada görünür.</div></div>
        </div>

        <!-- UÇAKLAR SEKMESİ -->
        <div class="tab-body" id="tab-ac">
            <div class="search-row"><input type="text" id="ac-q" class="search-box" placeholder="Çağrı kodu, ICAO24 veya ülke filtrele..."></div>
            <div class="chips">
                <button class="mini-action-btn on" data-act="chipAlt" data-v="all">HEPSİ</button>
                <button class="mini-action-btn" data-act="chipAlt" data-v="low">ALÇAK</button>
                <button class="mini-action-btn" data-act="chipAlt" data-v="mid">ORTA</button>
                <button class="mini-action-btn" data-act="chipAlt" data-v="high">YÜKSEK</button>
                <button class="mini-action-btn" id="chip-ground" data-act="hideGround">YERDEKİLERİ GİZLE</button>
            </div>
            <div class="row-between"><span>Sırala</span>
                <select id="ac-sort" class="set-select">
                    <option value="dist">Aktif alana uzaklık</option><option value="alt">İrtifa</option>
                    <option value="spd">Hız</option><option value="call">Çağrı kodu</option>
                </select>
            </div>
            <div class="sec-hdr"><span>HAVA ARAÇLARI <span class="gold" id="ac-list-count">0</span></span><button class="mini-action-btn" data-act="acCsv">CSV İNDİR</button></div>
            <div id="ac-list"></div>
        </div>

        <!-- OLAYLAR SEKMESİ -->
        <div class="tab-body" id="tab-log">
            <div class="sec-hdr first"><span>OLAY KAYDI</span>
                <span><button class="mini-action-btn" data-act="csv">CSV İNDİR</button> <button class="mini-action-btn danger" data-act="clearLog">TEMİZLE</button></span>
            </div>
            <div id="ev-list"><div class="empty">Alana giriş, çıkış, yaklaşma ve acil durum olayları burada kaydedilir.</div></div>
        </div>

        <!-- DEFTER SEKMESİ -->
        <div class="tab-body" id="tab-note">
            <div class="sec-hdr first"><span>İZLEME LİSTESİ</span><span class="gold">★</span></div>
            <div class="search-row"><input type="text" id="watch-in" class="search-box" placeholder="Çağrı kodu öneki veya ICAO24 (THY, 4BA1C2)"><button class="search-go" data-act="wAdd">EKLE</button></div>
            <div id="watch-list" class="chips"></div>
            <div class="sec-hdr"><span>GÖZLEM DEFTERİ</span><span><button class="mini-action-btn" data-act="noteCsv">CSV</button> <button class="mini-action-btn danger" data-act="noteClear">TEMİZLE</button></span></div>
            <div id="note-list"></div>
        </div>

        <!-- AYAR SEKMESİ -->
        <div class="tab-body" id="tab-set">
            <div class="sec-hdr first"><span>VERİ</span></div>
            <div class="set-row"><span>Yenileme aralığı<small>Daha uzun aralık API kredisini korur</small></span>
                <select class="set-select" data-set="refresh"><option value="10">10 sn</option><option value="15">15 sn</option><option value="30">30 sn</option><option value="60">60 sn</option></select></div>
            <div class="set-row"><span>Birimler</span>
                <select class="set-select" data-set="units"><option value="av">Havacılık (FT / KT)</option><option value="metric">Metrik (M / KM/SA)</option></select></div>
            <div class="set-row"><span>Yumuşak hareket<small>Uçaklar yenilemeler arasında ilerler</small></span><label class="sw"><input type="checkbox" data-set="smooth"><span></span></label></div>
            <div class="sec-hdr"><span>ALARM</span></div>
            <div class="set-row"><span>Alarm sesi</span><label class="sw"><input type="checkbox" data-set="sound"><span></span></label></div>
            <div class="set-row"><span>Sesli anons</span><label class="sw"><input type="checkbox" data-set="voice"><span></span></label></div>
            <div class="set-row"><span>Yerdeki uçakları sayma<small>Havalimanı yakınındaki alanlarda yanlış alarmı önler</small></span><label class="sw"><input type="checkbox" data-set="ignoreGround"><span></span></label></div>
            <div class="set-row"><span>Yaklaşma uyarısı</span><label class="sw"><input type="checkbox" data-set="warn"><span></span></label></div>
            <div class="set-row"><span>Yaklaşma penceresi</span>
                <select class="set-select" data-set="eta"><option value="2">2 dk</option><option value="5">5 dk</option><option value="10">10 dk</option><option value="20">20 dk</option></select></div>
            <div class="sec-hdr"><span>HARİTA</span></div>
            <div class="set-row"><span>Gece / gündüz sınırı</span><label class="sw"><input type="checkbox" data-set="terminator"><span></span></label></div>
            <div class="set-row"><span>Çağrı kodu etiketleri</span><label class="sw"><input type="checkbox" data-set="labels"><span></span></label></div>
            <div class="set-row"><span>Tüm uçak izleri</span><label class="sw"><input type="checkbox" data-set="trails"><span></span></label></div>
            <div class="set-row"><span>Havalimanları</span><label class="sw"><input type="checkbox" data-set="airports"><span></span></label></div>
            <div class="set-row"><span>Trafik ısı haritası<small>Son taramalardaki uçak yoğunluğu, hava koridorlarını gösterir</small></span><label class="sw"><input type="checkbox" data-set="heat"><span></span></label></div>
            <div class="set-row"><span>Hız vektörleri<small>Her uçağın 1 dk sonraki konumuna çizgi</small></span><label class="sw"><input type="checkbox" data-set="vectors"><span></span></label></div>
            <div class="set-row"><span>Yan widget'lar</span><label class="sw"><input type="checkbox" data-set="widgets"><span></span></label></div>
            <div class="set-row"><span>Radar rengi</span>
                <select class="set-select" data-set="accent"><option value="cyan">Camgöbeği</option><option value="green">Radar yeşili</option><option value="amber">Kehribar</option><option value="violet">Mor</option></select></div>
            <div class="sec-hdr"><span>SİSTEM</span></div>
            <div class="set-row"><span>Açılış animasyonu<small>Sayfa açılırken radar ve hoş geldiniz sahnesi</small></span><label class="sw"><input type="checkbox" data-set="intro"><span></span></label></div>
            <div class="t-row"><span>API modu</span><span id="s-mode">—</span></div>
            <div class="t-row"><span>Kalan kredi</span><span id="s-credit">—</span></div>
            <div class="t-row"><span>Veri yaşı</span><span id="s-age">—</span></div>
            <div style="margin-top:12px"><button class="mini-action-btn" style="width:100%;margin-bottom:6px" data-act="testAlarm">ALARMI TEST ET</button><button class="mini-action-btn danger" style="width:100%" data-act="resetAll">TÜM ALANLARI VE AYARLARI SIFIRLA</button></div>
        </div>
    </div>

    <!-- SOL ALT -->
    <div class="bottom-left-hud">
        <div class="legend">
            <span><i style="background:#ffea00"></i>&lt;10.000 FT</span><span><i style="background:#ff9100"></i>10–25 BİN</span>
            <span><i style="background:#00e5ff"></i>&gt;25.000 FT</span><span><i style="background:#8b949e"></i>YERDE</span>
        </div>
        <div class="view-pill-group glass">
            <button id="btn-3d" class="v-btn active" data-act="proj" data-v="globe" title="3D küre (1)">3D KÜRE</button>
            <button id="btn-2d" class="v-btn" data-act="proj" data-v="mercator" title="2D harita (2)">2D HARİTA</button>
            <div class="v-sep"></div>
            <button id="btn-map" class="v-btn active" data-act="base" data-v="dark" title="Karanlık harita (3)">KARANLIK</button>
            <button id="btn-sat" class="v-btn" data-act="base" data-v="sat" title="Uydu görüntüsü (4)">UYDU</button>
        </div>
        <div class="scalebar"><div id="sb-line"></div><span id="sb-txt"></span></div>
        <div class="coord-readout">İMLEÇ <span id="live-coords" class="val-cyan">39.0000, 35.5000</span> &nbsp;|&nbsp; YAKINLAŞTIRMA <span id="live-zoom" class="val-gold">4.8</span></div>
    </div>

    <!-- SAĞ ALT -->
    <div class="bottom-right-nav glass">
        <button class="nav-mini-btn" data-act="zoomIn" title="Yakınlaş (+)">+</button>
        <button class="nav-mini-btn" data-act="zoomOut" title="Uzaklaş (−)">−</button>
        <button class="nav-mini-btn" data-act="north" title="Kuzeyi yukarı al (N)">
            <svg id="compass-ic" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><polygon points="12 5 15 12 9 12" fill="#ff5252" stroke="none"/><polygon points="12 19 15 12 9 12" fill="currentColor" stroke="none"/></svg>
        </button>
    </div>

    <div id="emerg-banner" data-act="emergGo"></div>
    <div id="vignette"></div>
    <div class="toasts" id="toasts"></div>

    <!-- HARİTA -->
    <div id="map"></div>
    <canvas id="radar-canvas"></canvas>

    <!-- ALT DURUM ŞERİDİ -->
    <div class="bottom-bar">
        <span id="ticker-status" class="b-feed">● GÖKSEL RADAR AKTİF — Türkiye hava sahası canlı olarak izleniyor...</span>
        <div class="b-right">
            <span>S: Alan</span><span>Boşluk: Duraklat</span><span>?: Yardım</span>
            <span id="live-badge" class="b-online">● ÇEVRİMİÇİ</span>
        </div>
    </div>

    <!-- YARDIM -->
    <div id="help-modal" data-act="helpClose">
        <div class="help-box glass" onclick="event.stopPropagation()">
            <h2>G Ö K S E L</h2>
            <p>Spotter alanı kurduğunda sistem o bölgeyi gerçek bir radar gibi tarar: dönen tarama ışını, mesafe halkaları, yön ölçeği ve ışın geçtikçe parlayan hedef izleri. Bir uçak alana girdiğinde, çıktığında ya da kısa süre içinde girecek rotadaysa haber verilir. Alanın merkez noktasını sürükleyerek taşıyabilir, panelden menzilini değiştirebilirsin. Alanların sayfayı yenilesen de saklanır.</p>
            <div class="help-grid">
                <div><span>Spotter alanı kur</span><kbd>S</kbd></div><div><span>Mesafe / yön ölç</span><kbd>O</kbd></div>
                <div><span>Konumuma alan kur</span><kbd>G</kbd></div><div><span>Türkiye'ye odaklan</span><kbd>R</kbd></div>
                <div><span>Akışı duraklat / sürdür</span><kbd>Boşluk</kbd></div><div><span>Verileri yenile</span><kbd>Y</kbd></div>
                <div><span>Gece / gündüz sınırı</span><kbd>T</kbd></div><div><span>Çağrı kodu etiketleri</span><kbd>L</kbd></div>
                <div><span>Tüm uçak izleri</span><kbd>I</kbd></div><div><span>Havalimanları</span><kbd>A</kbd></div>
                <div><span>Paneli aç / kapat</span><kbd>P</kbd></div><div><span>Sesi aç / kapat</span><kbd>M</kbd></div>
                <div><span>3D küre / 2D harita</span><kbd>1</kbd> <kbd>2</kbd></div><div><span>Karanlık / uydu</span><kbd>3</kbd> <kbd>4</kbd></div>
                <div><span>Seçili uçağı takip et</span><kbd>K</kbd></div><div><span>Aktif alana odaklan</span><kbd>Z</kbd></div>
                <div><span>İzleri ve ölçümü temizle</span><kbd>X</kbd></div><div><span>Yakınlaş / uzaklaş</span><kbd>+</kbd> <kbd>−</kbd></div>
                <div><span>Kuzeyi yukarı al</span><kbd>N</kbd></div><div><span>Tam ekran</span><kbd>F</kbd></div>
                <div><span>Hız vektörleri</span><kbd>V</kbd></div><div><span>Yan widget'lar</span><kbd>W</kbd></div>
                <div><span>Seçili uçağı izleme listesine ekle</span><kbd>U</kbd></div><div><span>Seçili uçağı deftere ekle</span><kbd>B</kbd></div>
                <div><span>Trafik ısı haritası</span><kbd>H</kbd></div><div><span>Sinematik mod (arayüzü gizle)</span><kbd>C</kbd></div><div><span>Oto gezi (uçaktan uçağa)</span><kbd>E</kbd></div><div><span>Açılışı atla</span><kbd>Boşluk</kbd></div>
                <div><span>Seçimi / aracı iptal et</span><kbd>Esc</kbd></div><div><span>Haritaya çift tıkla</span><kbd>hızlı alan</kbd></div>
            </div>
        </div>
    </div>

    <!-- AÇILIŞ ANİMASYONU -->
    <div id="intro">
        <canvas id="intro-canvas"></canvas>
        <div class="intro-welcome" id="intro-welcome">
            <div class="iw-hello" id="intro-hello"></div>
            <div class="iw-title">HOŞ GELDİNİZ</div>
            <div class="iw-sub">GÖKSEL · SİVİL HAVA SAHASI VE SPOTTER RADARI</div>
            <div class="iw-bar"><i id="intro-bar"></i></div>
        </div>
        <button id="intro-skip" type="button">ATLA ›</button>
    </div>

    <script>
    (function () {
        'use strict';
        const $ = id => document.getElementById(id);
        const rad = d => d * Math.PI / 180, deg = r => r * 180 / Math.PI;

        // ---------- COĞRAFİ YARDIMCILAR ----------
        function hav(la1, lo1, la2, lo2) {
            const dLa = rad(la2 - la1), dLo = rad(lo2 - lo1);
            const a = Math.sin(dLa / 2) ** 2 + Math.cos(rad(la1)) * Math.cos(rad(la2)) * Math.sin(dLo / 2) ** 2;
            return 6371 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
        }
        function brg(la1, lo1, la2, lo2) {
            const y = Math.sin(rad(lo2 - lo1)) * Math.cos(rad(la2));
            const x = Math.cos(rad(la1)) * Math.sin(rad(la2)) - Math.sin(rad(la1)) * Math.cos(rad(la2)) * Math.cos(rad(lo2 - lo1));
            return (deg(Math.atan2(y, x)) + 360) % 360;
        }
        function dest(lat, lng, b, km) {
            const d = km / 6371, br = rad(b), la1 = rad(lat), lo1 = rad(lng);
            const la2 = Math.asin(Math.sin(la1) * Math.cos(d) + Math.cos(la1) * Math.sin(d) * Math.cos(br));
            const lo2 = lo1 + Math.atan2(Math.sin(br) * Math.sin(d) * Math.cos(la1), Math.cos(d) - Math.sin(la1) * Math.sin(la2));
            return [((deg(lo2) + 540) % 360) - 180, deg(la2)];
        }

        // ---------- DURUM VE KALICILIK ----------
        const LS = 'goksel.v2';
        const DEF = { refresh: 10, units: 'av', eta: 5, sound: true, voice: true, ignoreGround: true, warn: true, smooth: true,
                      trails: false, labels: false, airports: false, terminator: true, sweep: 'normal', defaultRadius: 15, hideGround: false,
                      vectors: false, widgets: true, accent: 'cyan', wcol: {}, intro: true, heat: false };
        const S = Object.assign({}, DEF);
        const F = { alt: 'all', q: '' };
        let zones = [], activeId = null, zoneSeq = 0;
        let tool = null, paused = false, pausedAt = 0, curProj = 'globe';
        let activeTab = 'radar', unread = 0, lastSearch = null;
        const EVENTS = [], COUNTS = [];
        let WATCH = [], NOTES = [];

        function save() {
            try { localStorage.setItem(LS, JSON.stringify({ S, activeId, watch: WATCH,
                zones: zones.map(z => ({ id: z.id, name: z.name, lat: z.lat, lng: z.lng, radius: z.radius, paused: z.paused })) })); } catch (e) {}
        }
        function load() {
            try { const j = JSON.parse(localStorage.getItem(LS) || 'null'); if (j) { Object.assign(S, j.S || {}); WATCH = j.watch || []; return j; } } catch (e) {}
            return null;
        }

        // ---------- BİÇİMLENDİRME ----------
        const U = () => S.units === 'av';
        const num = n => Math.round(n).toLocaleString('tr-TR');
        const fAlt = ft => U() ? num(ft) + ' FT' : num(ft * 0.3048) + ' M';
        const fSpd = kt => U() ? num(kt) + ' KT' : num(kt * 1.852) + ' KM/SA';
        const fVr = f => (f > 100 ? '▲ ' : f < -100 ? '▼ ' : '● ') + (U() ? num(Math.abs(f)) + ' FT/DK' : num(Math.abs(f) * 0.3048) + ' M/DK');
        const fFl = ft => ft >= 5000 ? 'FL' + String(Math.round(ft / 100)).padStart(3, '0') : num(ft) + ' FT';
        const fEta = s => { s = Math.round(s); return s >= 60 ? Math.floor(s / 60) + ' dk ' + (s % 60) + ' sn' : s + ' sn'; };
        const utc = d => d.toISOString().substr(11, 8) + 'Z';
        const callOf = a => a.callsign !== 'N/A' ? a.callsign : a.icao24.toUpperCase();
        function renk(a) { if (a.ground) return '#8b949e'; if (a.altitude < 10000) return '#ffea00'; if (a.altitude < 25000) return '#ff9100'; return '#00e5ff'; }
        const CAT = { 0: 'Bilinmiyor', 1: 'Bilgi yok', 2: 'Hafif', 3: 'Küçük', 4: 'Büyük', 5: 'Büyük (yüksek girdap)', 6: 'Ağır', 7: 'Yüksek performanslı', 8: 'Helikopter', 9: 'Planör', 10: 'Balon', 11: 'Paraşütçü', 12: 'Ultralight', 14: 'İHA', 15: 'Uzay aracı', 16: 'Acil durum aracı', 17: 'Servis aracı' };
        const EMERG = { '7500': 'KAÇIRMA', '7600': 'TELSİZ ARIZASI', '7700': 'GENEL ACİL DURUM' };
        const AIRLINES = { THY: 'Türk Hava Yolları', PGT: 'Pegasus', SXS: 'SunExpress', AJA: 'AnadoluJet', FHY: 'Freebird', CAI: 'Corendon', OHY: 'Onur Air',
            UAE: 'Emirates', QTR: 'Qatar Airways', ETD: 'Etihad', FDB: 'flydubai', SVA: 'Saudia', GFA: 'Gulf Air', OMA: 'Oman Air', KAC: 'Kuwait Airways', IAW: 'Iraqi Airways',
            DLH: 'Lufthansa', BAW: 'British Airways', AFR: 'Air France', KLM: 'KLM', RYR: 'Ryanair', WZZ: 'Wizz Air', EZY: 'easyJet', AEE: 'Aegean', VLG: 'Vueling',
            AUA: 'Austrian', SWR: 'Swiss', BEL: 'Brussels Airlines', ITY: 'ITA Airways', LOT: 'LOT Polish', CSA: 'Czech Airlines', TAP: 'TAP Portugal', IBE: 'Iberia',
            UAL: 'United', DAL: 'Delta', AAL: 'American', FDX: 'FedEx', UPS: 'UPS', GEC: 'Lufthansa Cargo', CLX: 'Cargolux', AZG: 'Silk Way West', ABW: 'AirBridgeCargo',
            ELY: 'El Al', MSR: 'EgyptAir', RJA: 'Royal Jordanian', MEA: 'Middle East Airlines', IRA: 'Iran Air', IRM: 'Mahan Air', AHY: 'Azerbaijan Airlines',
            AFL: 'Aeroflot', SDM: 'Rossiya', UZB: 'Uzbekistan Airways', ETH: 'Ethiopian', RAM: 'Royal Air Maroc', DAH: 'Air Algérie', TAR: 'Tunisair',
            AIC: 'Air India', PIA: 'Pakistan Intl', SIA: 'Singapore Airlines', CPA: 'Cathay Pacific', THA: 'Thai Airways', KAL: 'Korean Air', QFA: 'Qantas' };
        const ACC = { cyan: [0, 229, 255], green: [0, 255, 120], amber: [255, 171, 64], violet: [190, 140, 255] };
        let ACC_RGB = '0,229,255', stTick = 0;
        const CITIES = [['İSTANBUL', 41.01, 28.98], ['ANKARA', 39.93, 32.86], ['İZMİR', 38.42, 27.14], ['ANTALYA', 36.90, 30.70],
                        ['ADANA', 37.00, 35.32], ['TRABZON', 41.00, 39.72], ['ERZURUM', 39.90, 41.27], ['DİYARBAKIR', 37.91, 40.24]];
        const WX = {};
        const WCODE = { 0: 'Açık', 1: 'Çoğunlukla açık', 2: 'Parçalı bulutlu', 3: 'Kapalı', 45: 'Sisli', 48: 'Kırağılı sis', 51: 'Hafif çise', 53: 'Çise', 55: 'Yoğun çise',
            61: 'Hafif yağmur', 63: 'Yağmur', 65: 'Kuvvetli yağmur', 71: 'Hafif kar', 73: 'Kar', 75: 'Yoğun kar', 80: 'Sağanak', 81: 'Sağanak', 82: 'Şiddetli sağanak', 95: 'Fırtına', 96: 'Dolulu fırtına', 99: 'Şiddetli dolu' };
        const esc = t => String(t).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
        function airlineOf(a) { const m = /^([A-Z]{3})\d/.exec(a.callsign || ''); return m && AIRLINES[m[1]] ? AIRLINES[m[1]] : ''; }
        function matchWatch(a) { const c = callOf(a).toUpperCase(), h = a.icao24.toUpperCase(); return WATCH.some(w => h === w || c.startsWith(w)); }
        function spark(arr, color) {
            if (arr.length < 2) return '<div class="empty" style="padding:6px 0">Veri toplanıyor…</div>';
            const mn = Math.min.apply(null, arr), mx = Math.max.apply(null, arr), rg = (mx - mn) || 1;
            const pts = arr.map((v, i) => (i / (arr.length - 1) * 100).toFixed(1) + ',' + (28 - (v - mn) / rg * 26).toFixed(1)).join(' ');
            return '<svg class="spark" viewBox="0 0 100 30" preserveAspectRatio="none"><polyline points="' + pts + '" fill="none" stroke="' + color + '" stroke-width="1.6" vector-effect="non-scaling-stroke"/></svg>';
        }
        function download(name, text) {
            const url = URL.createObjectURL(new Blob(['\ufeff' + text], { type: 'text/csv;charset=utf-8' }));
            const a = document.createElement('a'); a.href = url; a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
        }

        // ---------- SES VE ANONS ----------
        let AUD = null, lastSay = 0;
        function audio() {
            if (!AUD) { try { AUD = new (window.AudioContext || window.webkitAudioContext)(); } catch (e) {} }
            if (AUD && AUD.state === 'suspended') AUD.resume();
            return AUD;
        }
        const SND = { enter: [[587, .12], [880, .22]], exit: [[660, .12], [440, .2]], approach: [[740, .16, 'triangle']],
                      emerg: [[880, .15, 'square', .06], [660, .15, 'square', .06], [880, .15, 'square', .06], [660, .15, 'square', .06]], info: [[660, .1]], watch: [[784, .1], [988, .1], [1319, .22]] };
        function beep(type) {
            if (!S.sound || !SND[type]) return;
            const ctx = audio(); if (!ctx) return;
            let t = ctx.currentTime;
            SND[type].forEach(([f, d, w, v]) => {
                const o = ctx.createOscillator(), g = ctx.createGain();
                o.type = w || 'sine'; o.frequency.value = f; g.gain.setValueAtTime(v || 0.1, t);
                g.gain.exponentialRampToValueAtTime(0.001, t + d); o.connect(g); g.connect(ctx.destination); o.start(t); o.stop(t + d); t += d * 0.9;
            });
        }
        function say(text, force) {
            if (!S.voice || !window.speechSynthesis) return;
            const n = Date.now(); if (!force && n - lastSay < 3000) return; lastSay = n;
            const u = new SpeechSynthesisUtterance(text); u.lang = 'tr-TR'; window.speechSynthesis.speak(u);
        }

        // ---------- BİLDİRİM / OLAY ----------
        let tickerHold = 0;
        function setTicker(t, hold) { $('ticker-status').textContent = t; tickerHold = Date.now() + (hold || 4000); }
        function toast(msg, type, ms) {
            const el = document.createElement('div'); el.className = 'toast t-' + (type || 'info'); el.textContent = msg;
            const box = $('toasts'); box.appendChild(el); while (box.children.length > 4) box.firstChild.remove();
            setTimeout(() => el.remove(), ms || 6000);
        }
        function pushEvent(type, z, a, text, opt) {
            opt = opt || {};
            EVENTS.unshift({ t: new Date(), type, zone: z ? z.name : '', call: a ? callOf(a) : '', text });
            if (EVENTS.length > 300) EVENTS.pop();
            if (activeTab !== 'log') { unread++; const b = $('bd-log'); b.textContent = unread; b.style.display = 'block'; }
            renderEvents();
            toast(text, type);
            if (opt.silent) return;
            beep(type);
            if (type === 'enter') say('Dikkat. ' + z.name + ' alanına ' + callOf(a).split('').join(' ') + ' çağrı kodlu hava aracı giriş yaptı.');
            if (type === 'emerg') say('Acil durum. ' + callOf(a).split('').join(' ') + ' acil durum kodu yayınlıyor.', true);
            if (type === 'watch') say('İzleme listenizdeki ' + callOf(a).split('').join(' ') + ' hava sahasında.');
        }
        function renderEvents() {
            const box = $('ev-list');
            if (!EVENTS.length) { box.innerHTML = '<div class="empty">Alana giriş, çıkış, yaklaşma ve acil durum olayları burada kaydedilir.</div>'; return; }
            box.innerHTML = EVENTS.slice(0, 120).map(e => '<div class="ev-row"><span class="tm">' + utc(e.t) + '</span><span class="ev-' + e.type + '">' + esc(e.text) + '</span></div>').join('');
        }

        // ---------- HARİTA ----------
        const darkStyle = 'https://tiles.openfreemap.org/styles/dark';
        const satStyle = { version: 8, sources: { 'esri-sat': { type: 'raster', tileSize: 256,
            tiles: ['https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}'] } },
            layers: [{ id: 'esri-sat-layer', type: 'raster', source: 'esri-sat' }] };
        const map = new maplibregl.Map({ container: 'map', style: darkStyle, center: [35.0, 39.0], zoom: 4.8, pitch: 10 });

        const emptyLine = () => ({ type: 'Feature', geometry: { type: 'LineString', coordinates: [] }, properties: {} });
        const emptyMulti = () => ({ type: 'Feature', geometry: { type: 'MultiLineString', coordinates: [] }, properties: {} });
        const SRC = { trailsAll: emptyMulti(), trailSel: emptyLine(), pred: emptyLine(), ruler: emptyLine(), routeSel: emptyLine(), heat: { type: 'FeatureCollection', features: [] } };
        function setSrc(id, key, data) { SRC[key] = data; const s = map.getSource(id); if (s) s.setData(data); }
        function addSrc(id, data, layers) {
            if (map.getSource(id)) return;
            map.addSource(id, { type: 'geojson', data });
            layers.forEach(l => map.addLayer(Object.assign({ source: id }, l)));
        }
        function getNightPolygon() {
            const now = new Date(), start = new Date(Date.UTC(now.getUTCFullYear(), 0, 0));
            const doy = Math.floor((now - start) / 86400000);
            const decl = -23.44 * Math.cos((2 * Math.PI / 365) * (doy + 10)) * (Math.PI / 180);
            const h = now.getUTCHours() + now.getUTCMinutes() / 60 + now.getUTCSeconds() / 3600;
            const sunLon = (12 - h) * 15, pole = decl > 0 ? -89.9 : 89.9, c = [[-180, pole]];
            for (let lon = -180; lon <= 180; lon += 4) {
                const ha = rad(lon - sunLon);
                let lat = deg(Math.atan(-Math.cos(ha) / Math.tan(decl)));
                c.push([lon, Math.max(-85, Math.min(85, lat))]);
            }
            c.push([180, pole]); c.push([-180, pole]);
            return { type: 'Feature', geometry: { type: 'Polygon', coordinates: [c] }, properties: {} };
        }
        function initLayers() {
            addSrc('night-source', getNightPolygon(), [
                { id: 'night-layer', type: 'fill', paint: { 'fill-color': '#02040a', 'fill-opacity': S.terminator ? 0.42 : 0 } },
                { id: 'night-border', type: 'line', paint: { 'line-color': '#3b4b6b', 'line-width': 1, 'line-opacity': S.terminator ? 0.5 : 0 } }]);
            addSrc('trails-all', SRC.trailsAll, [{ id: 'trails-all-l', type: 'line', paint: { 'line-color': '#dfb15b', 'line-width': 1, 'line-opacity': 0.35 } }]);
            addSrc('trail-sel', SRC.trailSel, [{ id: 'trail-sel-l', type: 'line', paint: { 'line-color': '#dfb15b', 'line-width': 2.4, 'line-opacity': 0.95 } }]);
            addSrc('pred', SRC.pred, [{ id: 'pred-l', type: 'line', paint: { 'line-color': '#00e5ff', 'line-width': 1.6, 'line-dasharray': [2, 2], 'line-opacity': 0.8 } }]);
            addSrc('ruler', SRC.ruler, [{ id: 'ruler-l', type: 'line', paint: { 'line-color': '#dfb15b', 'line-width': 2, 'line-dasharray': [3, 2] } }]);
            addSrc('heat-src', SRC.heat, [{ id: 'heat-l', type: 'heatmap', layout: { visibility: S.heat ? 'visible' : 'none' }, paint: {
                'heatmap-weight': 1,
                'heatmap-intensity': ['interpolate', ['linear'], ['zoom'], 3, 0.7, 8, 1.6],
                'heatmap-radius': ['interpolate', ['linear'], ['zoom'], 3, 14, 8, 32],
                'heatmap-opacity': 0.8,
                'heatmap-color': ['interpolate', ['linear'], ['heatmap-density'], 0, 'rgba(0,0,0,0)', 0.2, 'rgba(0,229,255,0.35)', 0.5, 'rgba(223,177,91,0.65)', 0.8, 'rgba(255,145,0,0.85)', 1, 'rgba(255,82,82,0.95)'] } }]);
            addSrc('route-sel', SRC.routeSel, [{ id: 'route-sel-l', type: 'line', paint: { 'line-color': '#dfb15b', 'line-width': 1.6, 'line-dasharray': [4, 3], 'line-opacity': 0.85 } }]);
        }
        const HAS_GLOBE = typeof map.setProjection === 'function';
        map.on('style.load', () => { if (HAS_GLOBE) { try { map.setProjection({ type: curProj }); } catch (e) {} } initLayers(); });
        setInterval(() => { const s = map.getSource('night-source'); if (s) s.setData(getNightPolygon()); }, 60000);

        // ---------- UÇAK VERİSİ ----------
        const AC = {};
        let selId = null, follow = false;
        const PLANE = '<path d="M21 16v-2l-8-5V3.5c0-.83-.67-1.5-1.5-1.5S10 2.67 10 3.5V9l-8 5v2l8-2.5V19l-2 1.5V22l3.5-1 3.5 1v-1.5L13 19v-5.5l8 2.5z"/>';
        const HELI = '<circle cx="12" cy="11" r="3.2"/><rect x="11" y="13" width="2" height="8"/><rect x="3" y="10.2" width="18" height="1.6" rx=".8"/>';

        function pass(a) {
            if (S.hideGround && a.ground) return false;
            if (F.alt === 'low' && a.altitude >= 10000) return false;
            if (F.alt === 'mid' && (a.altitude < 10000 || a.altitude >= 25000)) return false;
            if (F.alt === 'high' && a.altitude < 25000) return false;
            if (F.q) { const q = F.q.toLowerCase(); if (!(a.callsign.toLowerCase().includes(q) || a.icao24.includes(q) || a.country.toLowerCase().includes(q))) return false; }
            return true;
        }
        function styleMarker(a) {
            const el = a.el, svg = el.firstChild, c = renk(a), heli = a.cat === 8;
            const sz = heli ? 16 : (a.cat === 5 || a.cat === 6) ? 21 : (a.cat === 2 || a.cat === 3) ? 14 : 17;
            svg.innerHTML = heli ? HELI : PLANE;
            svg.setAttribute('width', sz); svg.setAttribute('height', sz);
            svg.setAttribute('fill', c); svg.style.transform = 'rotate(' + a.heading + 'deg)';
            svg.style.filter = 'drop-shadow(0 0 3px ' + c + ')';
            el.lastChild.textContent = callOf(a) + (tipOf(a) ? ' · ' + tipOf(a) : '');
            el.title = callOf(a) + ' · ' + a.country;
            el.style.display = pass(a) ? '' : 'none';
            el.classList.toggle('watch', matchWatch(a));
        }
        function makeMarker(a) {
            const el = document.createElement('div'); el.className = 'aircraft-marker';
            el.innerHTML = '<svg viewBox="0 0 24 24"></svg><span class="ac-label"></span>';
            el.addEventListener('click', ev => { ev.stopPropagation(); selectAircraft(a.icao24); });
            a.el = el; a.mk = new maplibregl.Marker({ element: el }).setLngLat([a.lng, a.lat]).addTo(map);
            styleMarker(a);
        }
        function ingest(list, age) {
            const now = Date.now(), seen = {};
            list.forEach(f => {
                seen[f.icao24] = 1;
                let a = AC[f.icao24]; const isNew = !a; if (isNew) a = AC[f.icao24] = { trail: [], hist: [] };
                Object.assign(a, f); a.t = now - age * 1000; a.clat = f.lat; a.clng = f.lng;
                a.trail.push([f.lng, f.lat]); if (a.trail.length > 25) a.trail.shift();
                a.hist.push([a.altitude, a.velocity]); if (a.hist.length > 60) a.hist.shift();
                if (!a.mk) makeMarker(a); else styleMarker(a);
                if (isNew && matchWatch(a)) pushEvent('watch', null, a, '★ İZLEME LİSTESİ: ' + callOf(a) + ' (' + a.country + ') hava sahasında — ' + fAlt(a.altitude));
                if (EMERG[a.squawk]) {
                    if (a.emergSeen !== a.squawk) { a.emergSeen = a.squawk; pushEvent('emerg', null, a, 'ACİL: ' + callOf(a) + ' ' + a.squawk + ' (' + EMERG[a.squawk] + ') kodu yayınlıyor'); }
                } else a.emergSeen = null;
            });
            for (const id in AC) if (!seen[id]) {
                AC[id].mk.remove(); if (selId === id) selectAircraft(null); delete AC[id];
            }
            $('entity-count').textContent = Object.keys(AC).length;
            COUNTS.push(Object.keys(AC).length); if (COUNTS.length > 90) COUNTS.shift();
            heatSnap(list); updateTrailsAll(); updateEmergBanner();
        }
        function updateTrailsAll() {
            const lines = [];
            if (S.trails) for (const id in AC) { const t = AC[id].trail; if (t.length > 1 && pass(AC[id])) lines.push(t); }
            setSrc('trails-all', 'trailsAll', { type: 'Feature', geometry: { type: 'MultiLineString', coordinates: lines }, properties: {} });
        }
        function updateEmergBanner() {
            const list = Object.values(AC).filter(a => EMERG[a.squawk]), b = $('emerg-banner');
            if (!list.length) { b.classList.remove('show'); return; }
            b.textContent = '⚠ ACİL DURUM — ' + list.map(a => callOf(a) + ' ' + a.squawk + ' ' + EMERG[a.squawk]).join('  |  ');
            b.dataset.id = list[0].icao24; b.classList.add('show');
        }
        function now() { return paused ? pausedAt : Date.now(); }
        function tickPositions() {
            const n = now();
            for (const id in AC) {
                const a = AC[id];
                let lat = a.lat, lng = a.lng;
                if (S.smooth && !a.ground && a.velocity > 5) {
                    const dt = Math.min(Math.max((n - a.t) / 1000, 0), 25), m = a.velocity * 0.514444 * dt;
                    lat += (m * Math.cos(rad(a.heading))) / 111320;
                    lng += (m * Math.sin(rad(a.heading))) / (111320 * Math.cos(rad(lat)));
                }
                a.clat = lat; a.clng = lng; a.mk.setLngLat([lng, lat]);
            }
            if (selId && AC[selId]) {
                updateSelLines();
                if (follow) map.easeTo({ center: [AC[selId].clng, AC[selId].clat], duration: 600, easing: t => t });
            }
        }
        function updateSelLines() {
            const a = AC[selId]; if (!a) return;
            const t = a.trail.slice(); t.push([a.clng, a.clat]);
            setSrc('trail-sel', 'trailSel', { type: 'Feature', geometry: { type: 'LineString', coordinates: t.length > 1 ? t : [] }, properties: {} });
            let p = [];
            if (!a.ground && a.velocity > 40) p = [[a.clng, a.clat], dest(a.clat, a.clng, a.heading, a.velocity * 0.514444 / 1000 * S.eta * 60)];
            setSrc('pred', 'pred', { type: 'Feature', geometry: { type: 'LineString', coordinates: p }, properties: {} });
            const rc = routeCoords(a);
            setSrc('route-sel', 'routeSel', { type: 'Feature', geometry: { type: 'LineString', coordinates: rc.length > 1 ? rc : [] }, properties: {} });
        }

        // ---------- UÇAK BİLGİSİ: MODEL, TESCİL, ROTA, FOTOĞRAF ----------
        const TYPES = {
            A318: 'Airbus A318', A319: 'Airbus A319', A320: 'Airbus A320', A321: 'Airbus A321', A19N: 'Airbus A319neo', A20N: 'Airbus A320neo', A21N: 'Airbus A321neo',
            A332: 'Airbus A330-200', A333: 'Airbus A330-300', A338: 'Airbus A330-800neo', A339: 'Airbus A330-900neo', A342: 'Airbus A340-200', A343: 'Airbus A340-300', A346: 'Airbus A340-600',
            A359: 'Airbus A350-900', A35K: 'Airbus A350-1000', A388: 'Airbus A380-800', A306: 'Airbus A300-600', A310: 'Airbus A310', BCS1: 'Airbus A220-100', BCS3: 'Airbus A220-300',
            B732: 'Boeing 737-200', B733: 'Boeing 737-300', B734: 'Boeing 737-400', B735: 'Boeing 737-500', B736: 'Boeing 737-600', B737: 'Boeing 737-700', B738: 'Boeing 737-800', B739: 'Boeing 737-900',
            B37M: 'Boeing 737 MAX 7', B38M: 'Boeing 737 MAX 8', B39M: 'Boeing 737 MAX 9', B3XM: 'Boeing 737 MAX 10',
            B741: 'Boeing 747-100', B742: 'Boeing 747-200', B743: 'Boeing 747-300', B744: 'Boeing 747-400', B748: 'Boeing 747-8', B752: 'Boeing 757-200', B753: 'Boeing 757-300',
            B762: 'Boeing 767-200', B763: 'Boeing 767-300', B764: 'Boeing 767-400', B772: 'Boeing 777-200', B77L: 'Boeing 777-200LR', B773: 'Boeing 777-300', B77W: 'Boeing 777-300ER', B778: 'Boeing 777-8', B779: 'Boeing 777-9',
            B788: 'Boeing 787-8 Dreamliner', B789: 'Boeing 787-9 Dreamliner', B78X: 'Boeing 787-10 Dreamliner', MD11: 'McDonnell Douglas MD-11', MD82: 'McDonnell Douglas MD-82', MD83: 'McDonnell Douglas MD-83', MD88: 'McDonnell Douglas MD-88',
            E170: 'Embraer E170', E75L: 'Embraer E175', E75S: 'Embraer E175', E190: 'Embraer E190', E195: 'Embraer E195', E290: 'Embraer E190-E2', E295: 'Embraer E195-E2',
            CRJ2: 'Bombardier CRJ-200', CRJ7: 'Bombardier CRJ-700', CRJ9: 'Bombardier CRJ-900', CRJX: 'Bombardier CRJ-1000',
            AT43: 'ATR 42-300', AT45: 'ATR 42-500', AT72: 'ATR 72', AT76: 'ATR 72-600', DH8A: 'Dash 8-100', DH8B: 'Dash 8-200', DH8C: 'Dash 8-300', DH8D: 'Dash 8 Q400', SF34: 'Saab 340', F100: 'Fokker 100', F70: 'Fokker 70', RJ85: 'Avro RJ85',
            A124: 'Antonov An-124', A225: 'Antonov An-225', AN12: 'Antonov An-12', AN26: 'Antonov An-26', IL76: 'Ilyushin Il-76', IL96: 'Ilyushin Il-96', T154: 'Tupolev Tu-154', SU95: 'Sukhoi Superjet 100', C919: 'COMAC C919',
            C172: 'Cessna 172', C182: 'Cessna 182', C208: 'Cessna 208 Caravan', PC12: 'Pilatus PC-12', SR22: 'Cirrus SR22', TBM9: 'TBM 900', BE20: 'King Air 200', BE9L: 'King Air 90',
            C25A: 'Cessna CitationJet', C25B: 'Cessna CJ3', C25C: 'Cessna CJ4', C510: 'Cessna Citation Mustang', C525: 'Cessna CitationJet', C550: 'Cessna Citation II', C56X: 'Cessna Citation Excel', C680: 'Cessna Citation Sovereign', C750: 'Cessna Citation X',
            CL30: 'Challenger 300', CL35: 'Challenger 350', CL60: 'Challenger 600', GLF4: 'Gulfstream IV', GLF5: 'Gulfstream V', GLF6: 'Gulfstream G650', GL5T: 'Global 5000', GL7T: 'Global 7500', GLEX: 'Global Express',
            F2TH: 'Falcon 2000', F900: 'Falcon 900', FA7X: 'Falcon 7X', FA8X: 'Falcon 8X', E55P: 'Embraer Phenom 300', E50P: 'Embraer Phenom 100', LJ45: 'Learjet 45', H25B: 'Hawker 800', PC24: 'Pilatus PC-24',
            EC35: 'Airbus H135', EC45: 'Airbus H145', EC30: 'Airbus H130', AS50: 'Airbus H125', AS65: 'Airbus Dauphin', B06: 'Bell 206', B412: 'Bell 412', R44: 'Robinson R44', S76: 'Sikorsky S-76', S92: 'Sikorsky S-92', A109: 'AgustaWestland AW109', A139: 'AgustaWestland AW139', H60: 'Sikorsky UH-60',
            C130: 'Lockheed C-130 Hercules', C17: 'Boeing C-17', A400: 'Airbus A400M', K35R: 'Boeing KC-135'
        };
        const WORLD_APT = [
            ['EGLL', 'Londra Heathrow', 51.4706, -0.4619], ['EGKK', 'Londra Gatwick', 51.1537, -0.1821], ['LFPG', 'Paris Charles de Gaulle', 49.0097, 2.5479], ['LFPO', 'Paris Orly', 48.7233, 2.3794],
            ['EDDF', 'Frankfurt', 50.0379, 8.5622], ['EDDM', 'Münih', 48.3538, 11.7861], ['EDDB', 'Berlin Brandenburg', 52.3667, 13.5033], ['EHAM', 'Amsterdam Schiphol', 52.3105, 4.7683],
            ['EBBR', 'Brüksel', 50.9014, 4.4844], ['LEMD', 'Madrid Barajas', 40.4983, -3.5676], ['LEBL', 'Barselona', 41.2974, 2.0833], ['LPPT', 'Lizbon', 38.7813, -9.1359],
            ['LIRF', 'Roma Fiumicino', 41.8003, 12.2389], ['LIMC', 'Milano Malpensa', 45.6306, 8.7281], ['LGAV', 'Atina', 37.9364, 23.9445], ['LGTS', 'Selanik', 40.5197, 22.9709],
            ['LOWW', 'Viyana', 48.1103, 16.5697], ['LSZH', 'Zürih', 47.4647, 8.5492], ['LKPR', 'Prag', 50.1008, 14.26], ['LHBP', 'Budapeşte', 47.4369, 19.2556],
            ['LROP', 'Bükreş Otopeni', 44.5711, 26.0850], ['LBSF', 'Sofya', 42.6967, 23.4114], ['EPWA', 'Varşova Chopin', 52.1657, 20.9671], ['UUEE', 'Moskova Şeremetyevo', 55.9726, 37.4146],
            ['UUDD', 'Moskova Domodedovo', 55.4088, 37.9063], ['ULLI', 'St. Petersburg', 59.8003, 30.2625], ['UKBB', 'Kiev Boryspil', 50.345, 30.8947], ['UBBB', 'Bakü Haydar Aliyev', 40.4675, 50.0467],
            ['UGTB', 'Tiflis', 41.6692, 44.9547], ['UDYZ', 'Erivan Zvartnots', 40.1473, 44.3959], ['OMDB', 'Dubai', 25.2532, 55.3657], ['OMDW', 'Dubai Al Maktoum', 24.8967, 55.1614],
            ['OMAA', 'Abu Dabi', 24.4330, 54.6511], ['OTHH', 'Doha Hamad', 25.2731, 51.6081], ['OERK', 'Riyad', 24.9576, 46.6988], ['OEJN', 'Cidde', 21.6796, 39.1565],
            ['OKBK', 'Kuveyt', 29.2266, 47.9689], ['ORBI', 'Bağdat', 33.2625, 44.2346], ['ORER', 'Erbil', 36.2376, 43.9632], ['OIIE', 'Tahran İmam Humeyni', 35.4161, 51.1522],
            ['OLBA', 'Beyrut', 33.8209, 35.4884], ['OJAI', 'Amman Queen Alia', 31.7226, 35.9932], ['LLBG', 'Tel Aviv Ben Gurion', 32.0114, 34.8867], ['HECA', 'Kahire', 30.1219, 31.4056],
            ['LCLK', 'Larnaka', 34.8751, 33.6249], ['LCEN', 'Ercan', 35.1547, 33.4961], ['LMML', 'Malta', 35.8575, 14.4775], ['DTTA', 'Tunus', 36.851, 10.2272],
            ['GMMN', 'Kazablanka', 33.3675, -7.5898], ['DAAG', 'Cezayir', 36.691, 3.2154], ['HAAB', 'Addis Ababa', 8.9779, 38.7993], ['VIDP', 'Delhi', 28.5562, 77.1],
            ['OPKC', 'Karaçi', 24.9065, 67.1608], ['VHHH', 'Hong Kong', 22.308, 113.9185], ['WSSS', 'Singapur Changi', 1.3644, 103.9915], ['RKSI', 'Seul Incheon', 37.4602, 126.4407],
            ['KJFK', 'New York JFK', 40.6413, -73.7781], ['KEWR', 'New York Newark', 40.6895, -74.1745], ['KORD', 'Chicago O\'Hare', 41.9742, -87.9073], ['KIAD', 'Washington Dulles', 38.9531, -77.4565],
            ['CYYZ', 'Toronto Pearson', 43.6777, -79.6248], ['UTTT', 'Taşkent', 41.2579, 69.2812], ['UAAA', 'Almatı', 43.3521, 77.0405]
        ];
        let _apt = null;
        function aptOf(code) {
            if (!_apt) {
                _apt = {};
                WORLD_APT.forEach(a => { _apt[a[0]] = { n: a[1], lat: a[2], lng: a[3] }; });
                AIRPORTS.forEach(a => { _apt[a.icao] = { n: a.name, lat: a.lat, lng: a.lng }; });
            }
            return _apt[code] || null;
        }
        const INFO = {}, infoQ = [], PHOTO = {}, HEATBUF = [];
        let infoBusy = false, tourT = null;
        const tipOf = a => { const e = INFO[a.icao24]; return (e && e.d && e.d.typecode) || ''; };
        const tipTag = a => { const t = tipOf(a); return t ? t + ' · ' : ''; };
        function modelName(d) {
            const code = (d.typecode || '').toUpperCase();
            if (TYPES[code]) return TYPES[code] + ' (' + code + ')';
            const m = d.model || '', mf = d.manufacturer || '';
            const txt = (mf && !m.toLowerCase().startsWith(mf.toLowerCase().split(' ')[0]) ? mf + ' ' : '') + m;
            return (txt.trim() || code) + (code && txt.trim() ? ' (' + code + ')' : '');
        }
        function infoWant(a, front) {
            const id = a.icao24, e = INFO[id];
            if (e) { if (e.st === 'err' && Date.now() - e.t > 300000) delete INFO[id]; else return e.p; }
            let res; const p = new Promise(r => { res = r; });
            INFO[id] = { st: 'q', d: null, p, res, t: Date.now(), cs: a.callsign };
            if (front) infoQ.unshift(id); else infoQ.push(id);
            infoPump(); return p;
        }
        async function infoPump() {
            if (infoBusy) return; infoBusy = true;
            while (infoQ.length) {
                const id = infoQ.shift(), e = INFO[id]; if (!e || e.st !== 'q') continue;
                try {
                    const r = await fetch('/api/aircraft/' + id + (e.cs && e.cs !== 'N/A' ? '?cs=' + encodeURIComponent(e.cs) : ''));
                    if (!r.ok) throw new Error('http');
                    e.d = await r.json(); e.st = 'ok';
                } catch (x) { e.st = 'err'; e.t = Date.now(); }
                e.res(e.d);
                if (AC[id]) styleMarker(AC[id]);
                if (selId === id) updateCard();
                await new Promise(r => setTimeout(r, 120));
            }
            infoBusy = false;
        }
        function fillInfo(a) {
            const e = INFO[a.icao24];
            let model = '—', reg = '—', opr = '—', rt = '—', dst = '—';
            if (!e || e.st === 'q') { model = reg = opr = rt = 'Yükleniyor…'; }
            else if (e.st === 'err') { model = 'Bilgi alınamadı'; }
            else if (e.d && e.d.found) {
                model = modelName(e.d) || '—'; reg = e.d.registration || '—'; opr = e.d.operator || '—';
            } else { model = 'Veri tabanında yok'; }
            if (e && e.st === 'ok' && e.d && e.d.route && e.d.route.from && e.d.route.to) {
                const r = e.d.route, f = aptOf(r.from), t = aptOf(r.to);
                rt = esc(r.from) + (f ? ' · ' + esc(f.n) : '') + ' → ' + esc(r.to) + (t ? ' · ' + esc(t.n) : '');
                if (t && !a.ground && a.velocity > 50) {
                    const km = hav(a.clat, a.clng, t.lat, t.lng), mn = km / (a.velocity * 1.852) * 60;
                    dst = num(km) + ' KM · ' + (mn >= 60 ? Math.floor(mn / 60) + ' sa ' + Math.round(mn % 60) + ' dk' : Math.round(mn) + ' dk');
                }
            } else if (e && e.st === 'ok') rt = 'Bilinmiyor';
            $('c-model').textContent = model; $('c-reg').textContent = reg; $('c-opr').textContent = opr;
            $('c-route').innerHTML = rt; $('c-dest').textContent = dst;
        }
        async function loadPhoto(id) {
            const box = $('c-photo'); box.style.display = 'none'; box.innerHTML = '';
            let p = PHOTO[id];
            if (p === undefined) {
                PHOTO[id] = null;
                try {
                    const j = await (await fetch('https://api.planespotters.net/pub/photos/hex/' + id.toUpperCase())).json();
                    const f = j.photos && j.photos[0];
                    p = PHOTO[id] = f ? { src: (f.thumbnail_large || f.thumbnail || {}).src, link: f.link, by: f.photographer } : null;
                } catch (e) { p = PHOTO[id] = null; }
            }
            if (selId !== id || !p || !p.src || p.src.indexOf('https://') !== 0) return;
            const link = p.link && p.link.indexOf('https://www.planespotters.net/') === 0 ? p.link : 'https://www.planespotters.net';
            box.innerHTML = '<a href="' + esc(link) + '" target="_blank" rel="noopener"><img src="' + esc(p.src) + '" alt=""></a><div class="ph-credit">© ' + esc(p.by || 'Planespotters') + ' · Planespotters.net</div>';
            box.style.display = 'block';
        }
        function gcPts(la1, lo1, la2, lo2, n) {
            const p1 = [rad(la1), rad(lo1)], p2 = [rad(la2), rad(lo2)];
            const d = 2 * Math.asin(Math.sqrt(Math.sin((p2[0] - p1[0]) / 2) ** 2 + Math.cos(p1[0]) * Math.cos(p2[0]) * Math.sin((p2[1] - p1[1]) / 2) ** 2));
            if (d < 1e-6) return [[lo1, la1], [lo2, la2]];
            const out = [];
            for (let i = 0; i <= n; i++) {
                const f = i / n, A = Math.sin((1 - f) * d) / Math.sin(d), B = Math.sin(f * d) / Math.sin(d);
                const x = A * Math.cos(p1[0]) * Math.cos(p1[1]) + B * Math.cos(p2[0]) * Math.cos(p2[1]);
                const y = A * Math.cos(p1[0]) * Math.sin(p1[1]) + B * Math.cos(p2[0]) * Math.sin(p2[1]);
                const z = A * Math.sin(p1[0]) + B * Math.sin(p2[0]);
                out.push([deg(Math.atan2(y, x)), deg(Math.atan2(z, Math.hypot(x, y)))]);
            }
            return out;
        }
        function routeCoords(a) {
            const e = INFO[a.icao24], r = e && e.d && e.d.route; if (!r) return [];
            const f = aptOf(r.from), t = aptOf(r.to); if (!t) return [];
            const out = [];
            if (f) gcPts(f.lat, f.lng, a.clat, a.clng, 20).forEach(p => out.push(p)); else out.push([a.clng, a.clat]);
            gcPts(a.clat, a.clng, t.lat, t.lng, 24).forEach(p => out.push(p));
            return out;
        }
        function enterEvent(z, a) {
            if (!a) return;
            let fired = false;
            const go = () => {
                if (fired) return; fired = true;
                pushEvent('enter', z, a, z.name + ': ' + callOf(a) + (tipOf(a) ? ' [' + tipOf(a) + ']' : '') + ' (' + a.country + ') alana girdi — ' + fAlt(a.altitude));
            };
            const e = INFO[a.icao24];
            if (e && e.st !== 'q') { go(); return; }
            infoWant(a, true).then(go); setTimeout(go, 1200);
        }
        function heatSnap(list) {
            HEATBUF.push(list.map(f => [f.lng, f.lat])); if (HEATBUF.length > 12) HEATBUF.shift();
            updateHeat();
        }
        function updateHeat() {
            if (!S.heat) return;
            const feats = [];
            HEATBUF.forEach(snap => snap.forEach(p => feats.push({ type: 'Feature', geometry: { type: 'Point', coordinates: p }, properties: {} })));
            setSrc('heat-src', 'heat', { type: 'FeatureCollection', features: feats });
        }
        function heatApply() {
            if (map.getLayer('heat-l')) map.setLayoutProperty('heat-l', 'visibility', S.heat ? 'visible' : 'none');
            $('btn-heat').classList.toggle('active', !!S.heat);
            if (S.heat) updateHeat();
        }
        function tourStep() {
            const list = Object.values(AC).filter(a => !a.ground && a.velocity > 150 && pass(a));
            if (!list.length) return;
            const a = list[Math.floor(Math.random() * list.length)], id = a.icao24;
            selectAircraft(id);
            map.flyTo({ center: [a.clng, a.clat], zoom: 7.5, duration: 2500 });
            setTimeout(() => { if (selId === id) { follow = true; $('btn-follow').classList.add('on'); } }, 2700);
        }

        // ---------- UÇAK SEÇİMİ VE KART ----------
        function selectAircraft(id, fly) {
            if (selId && AC[selId]) AC[selId].el.classList.remove('sel');
            selId = id; follow = false; $('btn-follow').classList.remove('on');
            if (!id || !AC[id]) {
                selId = null; $('ac-card').classList.add('hidden');
                setSrc('trail-sel', 'trailSel', emptyLine()); setSrc('pred', 'pred', emptyLine()); setSrc('route-sel', 'routeSel', emptyLine()); $('c-photo').style.display = 'none'; return;
            }
            AC[id].el.classList.add('sel'); $('ac-card').classList.remove('hidden'); infoWant(AC[id], true); loadPhoto(id);
            updateCard(); updateSelLines();
            if (fly) map.flyTo({ center: [AC[id].clng, AC[id].clat], zoom: Math.max(map.getZoom(), 8) });
        }
        function updateCard() {
            const a = AC[selId]; if (!a) return;
            $('c-call').textContent = callOf(a);
            $('c-sub').textContent = a.ground ? 'YERDE' : 'HAVADA';
            $('c-icao').textContent = a.icao24.toUpperCase(); $('c-country').textContent = a.country;
            $('c-cat').textContent = CAT[a.cat] || '—'; $('c-air').textContent = airlineOf(a) || '—'; fillInfo(a);
            $('c-sp-alt').innerHTML = spark(a.hist.map(h => h[0]), '#00e5ff'); $('c-sp-spd').innerHTML = spark(a.hist.map(h => h[1]), '#dfb15b');
            $('c-sp-a-v').textContent = fAlt(a.altitude); $('c-sp-s-v').textContent = fSpd(a.velocity);
            $('btn-watch').classList.toggle('on', matchWatch(a));
            $('c-alt').textContent = fAlt(a.altitude); $('c-alt').style.color = renk(a);
            $('c-spd').textContent = fSpd(a.velocity); $('c-hdg').textContent = Math.round(a.heading) + '°';
            $('c-vr').textContent = a.ground ? '—' : fVr(a.vrate);
            $('c-sq').textContent = a.squawk ? a.squawk + (EMERG[a.squawk] ? ' ⚠ ' + EMERG[a.squawk] : '') : '—';
            $('c-sq').style.color = EMERG[a.squawk] ? '#ff5252' : '#fff';
            $('c-pos').textContent = a.clat.toFixed(3) + ', ' + a.clng.toFixed(3);
            let best = null;
            zones.forEach(z => { const d = hav(z.lat, z.lng, a.clat, a.clng); if (!best || d < best.d) best = { z, d }; });
            if (best) {
                const b = brg(best.z.lat, best.z.lng, a.clat, a.clng);
                $('c-zone').textContent = best.z.name + ': ' + best.d.toFixed(1) + ' KM / ' + Math.round(b) + '°';
                const ap = best.z.approaching.find(x => x.a === a);
                $('c-eta').textContent = best.d <= best.z.radius ? 'ALANDA' : ap ? fEta(ap.eta) : 'Rota alanı kesmiyor';
                $('c-eta').style.color = best.d <= best.z.radius ? '#ff5252' : ap ? '#ffab40' : '#fff';
            } else { $('c-zone').textContent = 'Alan seçilmedi'; $('c-eta').textContent = '—'; $('c-eta').style.color = '#fff'; }
        }

        // ---------- GÖZLEM ALANLARI ----------
        function activeZone() { return zones.find(z => z.id === activeId) || null; }
        function zoneEkle(lat, lng, name, opt) {
            opt = opt || {};
            if (zones.length >= 6) { toast('En fazla 6 gözlem alanı kurulabilir. Birini silip tekrar dene.', 'info'); return null; }
            const z = { id: opt.id || 'z' + Date.now().toString(36) + Math.floor(Math.random() * 99), name: name || 'ALAN ' + (++zoneSeq),
                lat, lng, radius: opt.radius || S.defaultRadius, rCur: 0, born: performance.now(), angle: 0, th: 0, paused: !!opt.paused,
                inside: new Set(), apprSet: new Set(), primed: false, contacts: [], approaching: [], hits: {}, names: {} };
            zones.push(z);
            const el = document.createElement('div'); el.className = 'zone-pin'; el.title = 'Sürükleyerek taşı — tıkla: seç';
            el.addEventListener('click', e => { e.stopPropagation(); setActive(z.id); });
            z.pin = new maplibregl.Marker({ element: el, draggable: true }).setLngLat([lng, lat]).addTo(map);
            z.pin.on('drag', () => { const l = z.pin.getLngLat(); z.lat = l.lat; z.lng = l.lng; });
            z.pin.on('dragend', () => { z.primed = false; z.hits = {}; save(); setTicker(z.name + ' yeni konuma taşındı.'); });
            setActive(z.id, true); renderZones(); save();
            if (!opt.silent) {
                setTicker('Gözlem alanı kuruldu (' + lat.toFixed(3) + ', ' + lng.toFixed(3) + ') — ' + z.radius + ' KM taranıyor.', 6000);
                say(z.radius + ' kilometrelik gözlem alanı aktif edildi.', true); beep('info');
            }
            return z;
        }
        function setActive(id, noRender) {
            activeId = id;
            zones.forEach(z => z.pin.getElement().style.zIndex = z.id === id ? 3 : 1);
            document.querySelectorAll('.zone-card').forEach(c => c.classList.toggle('active', c.dataset.id === id));
            save(); fetchWeather(activeZone());
        }
        function zoneSil(id) {
            const i = zones.findIndex(z => z.id === id); if (i < 0) return;
            zones[i].pin.remove(); zones.splice(i, 1);
            if (activeId === id) activeId = zones.length ? zones[0].id : null;
            renderZones(); save(); setTicker('Gözlem alanı kaldırıldı.');
        }
        function zoneFocus(z) {
            z = z || activeZone(); if (!z) return;
            const n = dest(z.lat, z.lng, 0, z.radius), s = dest(z.lat, z.lng, 180, z.radius), e = dest(z.lat, z.lng, 90, z.radius), w = dest(z.lat, z.lng, 270, z.radius);
            const open = !$('main-panel').classList.contains('hidden');
            map.fitBounds([[w[0], s[1]], [e[0], n[1]]], { padding: { top: 100, bottom: 70, left: 90, right: open ? 380 : 90 }, maxZoom: 13, pitch: 0 });
        }
        function renderZones() {
            const box = $('zone-list');
            if (!zones.length) {
                box.innerHTML = '<div class="empty">Henüz gözlem alanı yok.<br>Soldaki <strong class="g">hedef</strong> tuşuna bas ya da haritaya <strong class="c">çift tıkla</strong>.</div>'; return;
            }
            box.innerHTML = zones.map(z => '<div class="zone-card' + (z.id === activeId ? ' active' : '') + (z.paused ? ' paused' : '') + '" data-id="' + z.id + '" data-act="zoneSel">' +
                '<div class="zc-top"><span class="zc-dot"></span><input class="zc-name" data-zname="' + z.id + '" value="' + z.name.replace(/"/g, '&quot;') + '" maxlength="18"><span class="zc-count" id="zc-count-' + z.id + '">0</span></div>' +
                '<div class="zc-row"><input type="range" min="2" max="150" step="1" value="' + z.radius + '" data-zr="' + z.id + '"><span class="zc-km" id="zc-km-' + z.id + '">' + z.radius + ' KM</span></div>' +
                '<div class="zc-btns"><button class="mini-action-btn" data-act="zoneFocus" data-id="' + z.id + '">ODAKLA</button>' +
                '<button class="mini-action-btn" data-act="zonePause" data-id="' + z.id + '">' + (z.paused ? 'SÜRDÜR' : 'DURAKLAT') + '</button>' +
                '<button class="mini-action-btn danger" data-act="zoneDel" data-id="' + z.id + '">SİL</button></div></div>').join('');
        }
        function contactRows(list, appr) {
            return list.map(c => {
                const a = c.a;
                return '<div class="ac-row' + (appr ? ' appr' : '') + '" data-act="acRow" data-id="' + a.icao24 + '"><span class="dotc" style="background:' + renk(a) + '"></span>' +
                    '<span><b>' + esc(callOf(a)) + '</b><i>' + esc(tipTag(a) + a.country) + '</i></span><span class="r1">' + (appr ? fEta(c.eta) : c.d.toFixed(1) + ' KM ' + Math.round(c.b) + '°') + '</span><span class="r2">' + fAlt(a.altitude) + '</span></div>';
            }).join('');
        }
        function updateZoneLists() {
            zones.forEach(z => {
                const c = $('zc-count-' + z.id); if (c) c.textContent = z.contacts.length + ' UÇAK';
                const card = document.querySelector('.zone-card[data-id="' + z.id + '"]'); if (card) card.classList.toggle('alarm', z.contacts.length > 0);
                const pe = z.pin.getElement(); pe.classList.toggle('alarm', z.contacts.length > 0); pe.classList.toggle('paused', z.paused);
            });
            const z = activeZone();
            $('zone-contact-title').textContent = z ? z.name + ' · ' + z.contacts.length : '—';
            $('zone-appr-title').textContent = z ? z.name + ' · ' + z.approaching.length : '—';
            $('zone-contacts').innerHTML = z && z.contacts.length ? contactRows(z.contacts.slice().sort((a, b) => a.d - b.d), false) : '<div class="empty">' + (z ? (z.paused ? 'Bu alan duraklatıldı.' : 'Alan şu an boş.') : 'Alan seçildiğinde içindeki uçaklar burada listelenir.') + '</div>';
            $('zone-appr').innerHTML = z && z.approaching.length ? contactRows(z.approaching.slice().sort((a, b) => a.eta - b.eta), true) : '<div class="empty">Alana giriş rotasındaki uçaklar burada görünür.</div>';
        }

        // ---------- HAVA DURUMU (Open-Meteo) ----------
        const hm = t => t.substr(11, 5), mins = t => parseInt(t.substr(11, 2), 10) * 60 + parseInt(t.substr(14, 2), 10);
        async function fetchWeather(z) {
            if (!z) { renderWx(null); return; }
            const w = WX[z.id];
            if (w && (w.pending || Date.now() - w.t < 600000)) { if (!w.pending) renderWx(z); return; }
            WX[z.id] = { t: 0, pending: true }; renderWx(z);
            try {
                const u = 'https://api.open-meteo.com/v1/forecast?latitude=' + z.lat.toFixed(3) + '&longitude=' + z.lng.toFixed(3) +
                    '&current=temperature_2m,wind_speed_10m,wind_direction_10m,cloud_cover,visibility,weather_code&daily=sunrise,sunset&timezone=auto&forecast_days=1';
                const j = await (await fetch(u)).json();
                if (!j.current) throw new Error('bos');
                WX[z.id] = { t: Date.now(), j };
            } catch (e) {
                delete WX[z.id];
                if (activeId === z.id) { const b = $('wx-body'); b.dataset.s = 'err'; b.innerHTML = '<div class="empty">Hava durumu alınamadı. Birkaç dakika sonra tekrar denenecek.</div>'; }
                return;
            }
            if (activeId === z.id) renderWx(z);
        }
        function renderWx(z) {
            const b = $('wx-body');
            if (!z) { if (b.dataset.s !== 'none') { b.dataset.s = 'none'; b.innerHTML = '<div class="empty">Bir gözlem alanı seçildiğinde o bölgenin hava durumu ve ışık koşulları burada görünür.</div>'; } return; }
            const w = WX[z.id];
            if (!w || !w.j) { if (b.dataset.s !== 'load') { b.dataset.s = 'load'; b.innerHTML = '<div class="empty">Yükleniyor…</div>'; } return; }
            b.dataset.s = 'ok';
            const j = w.j, c = j.current, d = j.daily || {};
            const wind = U() ? Math.round(c.wind_speed_10m / 1.852) + ' KT' : Math.round(c.wind_speed_10m) + ' KM/SA';
            const vis = c.visibility != null ? (c.visibility / 1000).toFixed(1) + ' KM' : '—';
            let light = '—', sr = '—', ss = '—';
            if (d.sunrise && d.sunset) {
                const nowL = new Date(Date.now() + (j.utc_offset_seconds || 0) * 1000).toISOString(), n = mins(nowL), a = mins(d.sunrise[0]), sn = mins(d.sunset[0]);
                sr = hm(d.sunrise[0]); ss = hm(d.sunset[0]);
                light = n < a - 30 ? 'Gece' : n < a ? 'Alaca karanlık' : n < a + 60 ? 'Altın saat' : n < sn - 60 ? 'Gündüz' : n < sn ? 'Altın saat' : n < sn + 30 ? 'Alaca karanlık' : 'Gece';
            }
            const cl = c.cloud_cover, vk = c.visibility == null ? 99 : c.visibility / 1000;
            let q = ['ZAYIF', '#ff5252']; if (vk >= 10 && cl <= 50) q = ['İYİ', '#00e676']; else if (vk >= 5 && cl <= 80) q = ['ORTA', '#ffab40'];
            const cell = (l, v) => '<div class="wx-cell">' + l + '<b>' + v + '</b></div>';
            b.innerHTML = '<div class="wx-grid">' + cell('HAVA', WCODE[c.weather_code] || '—') + cell('SICAKLIK', Math.round(c.temperature_2m) + ' °C') +
                cell('RÜZGÂR', wind + ' · ' + Math.round(c.wind_direction_10m) + '°') + cell('BULUT', '%' + cl) + cell('GÖRÜŞ', vis) + cell('IŞIK', light) +
                cell('GÜN DOĞUMU', sr) + cell('GÜN BATIMI', ss) + '</div><div class="t-row" style="margin-top:8px"><span>SPOTTER KOŞULU</span><span style="color:' + q[1] + '">' + q[0] + '</span></div>';
        }

        // ---------- İSTATİSTİK ----------
        function updateStats() {
            if (!S.widgets || S.wcol.stats) return;
            const list = Object.values(AC), n = list.length, air = list.filter(a => !a.ground);
            const avg = air.length ? air.reduce((t, a) => t + a.altitude, 0) / air.length : 0;
            const fast = air.reduce((m, a) => !m || a.velocity > m.velocity ? a : m, null), high = air.reduce((m, a) => !m || a.altitude > m.altitude ? a : m, null);
            const low = air.filter(a => a.altitude < 10000).length, mid = air.filter(a => a.altitude >= 10000 && a.altitude < 25000).length, hi = air.length - low - mid;
            const cs = {}; list.forEach(a => { cs[a.country] = (cs[a.country] || 0) + 1; });
            const top = Object.entries(cs).sort((a, b) => b[1] - a[1]).slice(0, 5);
            const alc = {}; list.forEach(a => { const n = airlineOf(a); if (n) alc[n] = (alc[n] || 0) + 1; });
            const topAl = Object.entries(alc).sort((a, b) => b[1] - a[1]).slice(0, 5);
            const bar = (l, v, t, c) => '<div class="bar-row"><span>' + esc(l) + '</span><div class="bar"><i style="width:' + (t ? v / t * 100 : 0).toFixed(0) + '%;background:' + c + '"></i></div><b>' + v + '</b></div>';
            $('st-title').textContent = n + ' UÇAK';
            $('st-body').innerHTML =
                '<div class="t-row"><span>HAVADA / YERDE</span><span>' + air.length + ' / ' + (n - air.length) + '</span></div>' +
                '<div class="t-row"><span>ORT. İRTİFA</span><span>' + (air.length ? fAlt(avg) : '—') + '</span></div>' +
                '<div class="t-row"><span>EN HIZLI</span><span>' + (fast ? esc(callOf(fast)) + ' · ' + fSpd(fast.velocity) : '—') + '</span></div>' +
                '<div class="t-row"><span>EN YÜKSEK</span><span>' + (high ? esc(callOf(high)) + ' · ' + fAlt(high.altitude) : '—') + '</span></div>' +
                '<div class="sp-lbl"><span>İRTİFA DAĞILIMI</span></div>' + bar('ALÇAK', low, air.length, '#ffea00') + bar('ORTA', mid, air.length, '#ff9100') + bar('YÜKSEK', hi, air.length, '#00e5ff') +
                '<div class="sp-lbl"><span>ÜLKELERE GÖRE</span></div>' + top.map(t => bar(t[0].substr(0, 11), t[1], top[0][1], 'var(--gold)')).join('') +
                (topAl.length ? '<div class="sp-lbl"><span>HAVAYOLLARI</span></div>' + topAl.map(t => bar(t[0].substr(0, 11), t[1], topAl[0][1], '#d1b3ff')).join('') : '') +
                '<div class="sp-lbl"><span>UÇAK SAYISI (SON OTURUM)</span></div>' + spark(COUNTS, 'var(--cyan)');
        }

        // ---------- İZLEME LİSTESİ VE GÖZLEM DEFTERİ ----------
        function saveNotes() { try { localStorage.setItem('goksel.notes', JSON.stringify(NOTES)); } catch (e) {} }
        function renderNotes() {
            $('watch-list').innerHTML = WATCH.length ? WATCH.map((w, i) => '<span class="chip-x">★ ' + esc(w) + '<button data-act="wDel" data-i="' + i + '">✕</button></span>').join('') :
                '<div class="empty">Çağrı kodu öneki (THY, PGT) veya ICAO24 ekle. Listedeki uçak hava sahasına girince haber verilir.</div>';
            $('note-list').innerHTML = NOTES.length ? NOTES.map((n, i) => '<div class="note-row"><div class="nh"><span>' + esc(n.time) + '</span><button class="mini-action-btn danger" data-act="noteDel" data-i="' + i + '">SİL</button></div>' +
                '<b>' + esc(n.call) + '</b> · ' + esc(n.icao) + ' · ' + esc(n.country) + '<br>' + esc(n.alt) + ' · ' + esc(n.spd) + ' · ' + esc(n.pos) +
                (n.note ? '<br><span style="color:#c9d1d9">' + esc(n.note) + '</span>' : '') + '</div>').join('') :
                '<div class="empty">Henüz kayıt yok. Bir uçak seçip DEFTERE EKLE tuşuna bas (B).</div>';
        }
        function restyleAll() { for (const id in AC) styleMarker(AC[id]); }

        // ---------- ANALİZ (alan içi / yaklaşan / olaylar) ----------
        function analyze() {
            zones.forEach(z => {
                z.contacts = []; z.approaching = [];
                if (z.paused) { z.inside = new Set(); z.apprSet = new Set(); z.primed = false; return; }
                const cos = Math.cos(rad(z.lat)), inside = new Set(), apprNow = new Set();
                for (const id in AC) {
                    const a = AC[id]; if (S.ignoreGround && a.ground) continue;
                    const d = hav(z.lat, z.lng, a.clat, a.clng);
                    if (d <= z.radius) { z.contacts.push({ a, d, b: brg(z.lat, z.lng, a.clat, a.clng) }); inside.add(id); z.names[id] = callOf(a); continue; }
                    if (!S.warn || a.ground || a.velocity < 60) continue;
                    const sp = a.velocity * 0.514444 / 1000;
                    if (d > z.radius + sp * S.eta * 60) continue;
                    const px = (a.clng - z.lng) * 111.32 * cos, py = (a.clat - z.lat) * 110.574;
                    const vx = sp * Math.sin(rad(a.heading)), vy = sp * Math.cos(rad(a.heading));
                    const A = vx * vx + vy * vy, B = 2 * (px * vx + py * vy), C = px * px + py * py - z.radius * z.radius, disc = B * B - 4 * A * C;
                    if (A > 0 && disc >= 0) {
                        const t = (-B - Math.sqrt(disc)) / (2 * A);
                        if (t > 0 && t <= S.eta * 60) { z.approaching.push({ a, d, eta: t, ep: [z.lng + (px + vx * t) / (111.32 * cos), z.lat + (py + vy * t) / 110.574] }); apprNow.add(id); }
                    }
                }
                if (!z.primed) {
                    z.primed = true; z.inside = inside; z.apprSet = apprNow;
                    if (inside.size) pushEvent('info', z, null, z.name + ': tarama başladığında alanda ' + inside.size + ' hava aracı vardı.', { silent: true });
                    return;
                }
                inside.forEach(id => { if (!z.inside.has(id)) enterEvent(z, AC[id]); });
                z.inside.forEach(id => { if (!inside.has(id)) pushEvent('exit', z, AC[id] || null, z.name + ': ' + (z.names[id] || id) + ' alandan ayrıldı'); });
                z.approaching.forEach(ap => { if (!z.apprSet.has(ap.a.icao24)) pushEvent('approach', z, ap.a, z.name + ': ' + callOf(ap.a) + ' yaklaşıyor — tahmini giriş ' + fEta(ap.eta)); });
                z.inside = inside; z.apprSet = apprNow;
            });
            const az0 = activeZone();
            if (az0) { az0.contacts.slice().sort((x, y) => x.d - y.d).slice(0, 25).forEach(c => infoWant(c.a)); az0.approaching.slice(0, 10).forEach(c => infoWant(c.a)); }
            updateStatus(); updateZoneLists();
            if (++stTick % 2 === 0) updateStats();
            const az = activeZone(); $('scope-title').textContent = az ? az.name : '—'; $('wx-title').textContent = az ? az.name : '—';
            if (!az) renderWx(null);
            if (selId) updateCard();
            if (activeTab === 'ac') renderAcList();
        }
        function updateStatus() {
            const alarm = zones.filter(z => z.contacts.length), appr = zones.filter(z => z.approaching.length);
            const hud = $('alarm-hud'), total = zones.reduce((n, z) => n + z.contacts.length, 0);
            $('inzone-count').textContent = total;
            $('main-panel').classList.toggle('alarm-active', alarm.length > 0); $('vignette').classList.toggle('on', alarm.length > 0);
            if (alarm.length) { hud.textContent = 'HEDEF ALANDA'; hud.style.color = '#ff5252'; }
            else if (appr.length) { hud.textContent = 'YAKLAŞIYOR'; hud.style.color = '#ffab40'; }
            else { hud.textContent = paused ? 'DURAKLATILDI' : 'SAKİN'; hud.style.color = paused ? '#ffab40' : '#00e676'; }
            document.title = (alarm.length ? '⚠ ' : '') + 'GÖKSEL // SİVİL HAVA SAHASI RADARI';
            const age = lastOk ? Math.round((Date.now() - lastOk) / 1000) : '—';
            const tf = $('ticker-status');
            if (Date.now() < tickerHold) return;
            tf.className = 'b-feed';
            if (alarm.length) {
                tf.className = 'b-feed alarm';
                tf.textContent = 'UYARI: ' + alarm.map(z => z.name + ' → ' + z.contacts.slice(0, 3).map(c => callOf(c.a) + ' ' + c.d.toFixed(1) + ' KM').join(', ')).join('  |  ');
            } else if (appr.length) {
                tf.className = 'b-feed appr';
                tf.textContent = 'YAKLAŞAN: ' + appr.map(z => z.name + ' → ' + z.approaching.slice(0, 3).map(c => callOf(c.a) + ' ' + fEta(c.eta)).join(', ')).join('  |  ');
            } else {
                tf.textContent = (paused ? '❚❚ AKIŞ DURAKLATILDI' : '● CANLI AKIŞ') + ': ' + Object.keys(AC).length + ' HAVA ARACI İZLENİYOR  |  ' + zones.length + ' GÖZLEM ALANI  |  SON VERİ: ' + age + ' sn önce';
            }
            const badge = $('live-badge'), stale = lastOk && (Date.now() - lastOk) > S.refresh * 3000 + 10000 && !paused;
            badge.textContent = paused ? '❚❚ DURAKLATILDI' : stale ? '● BAĞLANTI KOPUK' : '● ÇEVRİMİÇİ'; badge.classList.toggle('bad', !!stale);
            $('s-age').textContent = lastOk ? age + ' sn' : '—';
        }

        // ---------- RADAR ÇİZİMİ (CANVAS) ----------
        const cv = $('radar-canvas'), cx = cv.getContext('2d');
        let W = 0, H = 0;
        function resizeCv() {
            const d = window.devicePixelRatio || 1; W = innerWidth; H = innerHeight;
            cv.width = W * d; cv.height = H * d; cv.style.width = W + 'px'; cv.style.height = H + 'px'; cx.setTransform(d, 0, 0, d, 0, 0);
        }
        window.addEventListener('resize', resizeCv); resizeCv();
        const PERIOD = { slow: 7, normal: 4.5, fast: 2.5 };
        const ease = t => 1 - Math.pow(1 - t, 3);
        const P = (lng, lat) => map.project([lng, lat]);
        function ringPts(z, r, n) { const out = []; for (let i = 0; i <= n; i++) out.push(P.apply(null, dest(z.lat, z.lng, i * 360 / n, r))); return out; }
        function path(pts) { cx.beginPath(); pts.forEach((p, i) => i ? cx.lineTo(p.x, p.y) : cx.moveTo(p.x, p.y)); }
        function halo(txt, x, y, col, size, align) {
            cx.font = '700 ' + (size || 10) + 'px JetBrains Mono, monospace'; cx.textAlign = align || 'left';
            cx.lineWidth = 3; cx.strokeStyle = 'rgba(3,4,7,0.85)'; cx.strokeText(txt, x, y); cx.fillStyle = col; cx.fillText(txt, x, y);
        }
        const swept = (p, c, b) => p <= c ? (b > p && b <= c) : (b > p || b <= c);

        function drawZone(z, dt, tNow) {
            z.rCur += (z.radius - z.rCur) * Math.min(1, dt * 7); if (Math.abs(z.radius - z.rCur) < 0.02) z.rCur = z.radius;
            const born = Math.min(1, (tNow - z.born) / 1100), R = z.rCur * ease(born), alarm = z.contacts.length > 0;
            const col = z.paused ? '150,160,175' : alarm ? '255,82,82' : ACC_RGB;
            const act = z.id === activeId, c = P(z.lng, z.lat), e = P.apply(null, dest(z.lat, z.lng, 90, R));
            const rpx = Math.hypot(e.x - c.x, e.y - c.y);
            if (rpx < 1) return;

            const outer = ringPts(z, R, 96);
            const g = cx.createRadialGradient(c.x, c.y, 0, c.x, c.y, rpx);
            g.addColorStop(0, 'rgba(' + col + ',0.015)'); g.addColorStop(1, 'rgba(' + col + ',' + (alarm ? 0.16 : 0.1) + ')');
            path(outer); cx.fillStyle = g; cx.fill();

            // mesafe halkaları
            cx.setLineDash([2, 6]); cx.lineWidth = 1; cx.strokeStyle = 'rgba(' + col + ',0.28)';
            [1 / 3, 2 / 3].forEach(f => {
                path(ringPts(z, R * f, 72)); cx.stroke();
                if (rpx > 110) { const lp = P.apply(null, dest(z.lat, z.lng, 0, R * f)); halo((z.radius * f).toFixed(z.radius * f < 10 ? 1 : 0) + ' KM', lp.x + 4, lp.y - 3, 'rgba(' + col + ',0.8)', 8.5); }
            });
            cx.setLineDash([]);

            // yön çizgileri
            cx.strokeStyle = 'rgba(' + col + ',0.16)'; cx.lineWidth = 1; cx.beginPath();
            [0, 90].forEach(b => { const a1 = P.apply(null, dest(z.lat, z.lng, b, R)), a2 = P.apply(null, dest(z.lat, z.lng, b + 180, R)); cx.moveTo(a1.x, a1.y); cx.lineTo(a2.x, a2.y); });
            cx.stroke();

            // derece ölçeği
            if (rpx > 45) {
                cx.strokeStyle = 'rgba(' + col + ',0.7)'; cx.lineWidth = 1; cx.beginPath();
                for (let d = 0; d < 360; d += 10) {
                    const big = d % 30 === 0, p1 = P.apply(null, dest(z.lat, z.lng, d, R)), p2 = P.apply(null, dest(z.lat, z.lng, d, R * (big ? 1.06 : 1.03)));
                    cx.moveTo(p1.x, p1.y); cx.lineTo(p2.x, p2.y);
                }
                cx.stroke();
                if (rpx > 70) for (let d = 0; d < 360; d += 30) {
                    const lp = P.apply(null, dest(z.lat, z.lng, d, R * 1.13)), card = { 0: 'K', 90: 'D', 180: 'G', 270: 'B' }[d];
                    cx.textBaseline = 'middle'; halo(card || String(d), lp.x, lp.y, card ? '#dfb15b' : 'rgba(' + col + ',0.85)', card ? 11 : 8.5, 'center'); cx.textBaseline = 'alphabetic';
                }
            }

            // çevre çizgisi
            path(outer); cx.lineWidth = act ? 2.2 : 1.5; cx.strokeStyle = 'rgba(' + col + ',0.95)'; cx.shadowColor = 'rgba(' + col + ',1)'; cx.shadowBlur = alarm ? 18 : 10; cx.stroke(); cx.shadowBlur = 0;
            if (born < 1) { path(outer); cx.lineWidth = 4; cx.strokeStyle = 'rgba(255,255,255,' + (1 - born) * 0.8 + ')'; cx.stroke(); }

            // tarama ışını
            const period = PERIOD[S.sweep] || 4.5, prev = z.th;
            if (!z.paused) z.angle = (z.angle + dt * 360 / period) % 360;
            z.th = z.angle;
            const trail = 75, n = 30, step = trail / n, edge = [];
            for (let i = 0; i <= n; i++) edge.push(P.apply(null, dest(z.lat, z.lng, z.angle - trail + i * step, R)));
            for (let i = 0; i < n; i++) {
                cx.beginPath(); cx.moveTo(c.x, c.y); cx.lineTo(edge[i].x, edge[i].y); cx.lineTo(edge[i + 1].x, edge[i + 1].y); cx.closePath();
                cx.fillStyle = 'rgba(' + col + ',' + (Math.pow((i + 1) / n, 2.2) * 0.42).toFixed(3) + ')'; cx.fill();
            }
            if (!z.paused) {
                cx.beginPath(); cx.moveTo(c.x, c.y); cx.lineTo(edge[n].x, edge[n].y);
                cx.lineWidth = 2; cx.strokeStyle = 'rgba(' + col + ',0.95)'; cx.shadowColor = 'rgba(' + col + ',1)'; cx.shadowBlur = 12; cx.stroke(); cx.shadowBlur = 0;
            }

            // hedef izleri (ışın geçince parlar)
            z.contacts.forEach(ct => {
                const id = ct.a.icao24;
                if (!z.paused && swept(prev, z.angle, ct.b)) z.hits[id] = tNow;
                const h = z.hits[id] || 0, age = (tNow - h) / 1000, fade = h ? Math.max(0, 1 - age / period) : 0;
                const p = P(ct.a.clng, ct.a.clat);
                cx.beginPath(); cx.arc(p.x, p.y, 9, 0, 6.2832); cx.fillStyle = 'rgba(' + col + ',' + (0.1 + 0.45 * fade).toFixed(3) + ')'; cx.fill();
                cx.beginPath(); cx.arc(p.x, p.y, 11, 0, 6.2832); cx.lineWidth = 1.2; cx.strokeStyle = 'rgba(' + col + ',' + (0.35 + 0.55 * fade).toFixed(3) + ')'; cx.stroke();
                if (h && age < 1.3) { cx.beginPath(); cx.arc(p.x, p.y, 10 + age * 26, 0, 6.2832); cx.lineWidth = 1.5; cx.strokeStyle = 'rgba(' + col + ',' + ((1 - age / 1.3) * 0.8).toFixed(3) + ')'; cx.stroke(); }
                if (rpx > 50) {
                    cx.strokeStyle = 'rgba(' + col + ',0.5)'; cx.lineWidth = 1; cx.beginPath(); cx.moveTo(p.x + 8, p.y - 8); cx.lineTo(p.x + 18, p.y - 18); cx.lineTo(p.x + 22, p.y - 18); cx.stroke();
                    halo(callOf(ct.a) + '  ' + fFl(ct.a.altitude), p.x + 24, p.y - 15, 'rgba(255,255,255,' + (0.6 + 0.4 * fade).toFixed(2) + ')', 9.5);
                }
            });

            // yaklaşan uçaklar: giriş noktasına kesikli çizgi
            if (!z.paused) z.approaching.forEach(ap => {
                const p = P(ap.a.clng, ap.a.clat), q = P(ap.ep[0], ap.ep[1]), pulse = 0.5 + 0.5 * Math.sin(tNow / 220);
                cx.setLineDash([4, 4]); cx.lineWidth = 1.3; cx.strokeStyle = 'rgba(255,171,64,0.8)'; cx.beginPath(); cx.moveTo(p.x, p.y); cx.lineTo(q.x, q.y); cx.stroke(); cx.setLineDash([]);
                cx.beginPath(); cx.arc(p.x, p.y, 9 + pulse * 4, 0, 6.2832); cx.lineWidth = 1.3; cx.strokeStyle = 'rgba(255,171,64,' + (0.4 + pulse * 0.5) + ')'; cx.stroke();
                cx.beginPath(); cx.moveTo(q.x, q.y - 6); cx.lineTo(q.x + 5, q.y + 4); cx.lineTo(q.x - 5, q.y + 4); cx.closePath(); cx.fillStyle = '#ffab40'; cx.fill();
                halo(callOf(ap.a) + ' · ' + fEta(ap.eta), q.x + 9, q.y + 3, '#ffab40', 9);
            });

            // merkez ve ad
            const pr = ((tNow / 1800) % 1);
            cx.beginPath(); cx.arc(c.x, c.y, 8 + pr * 30, 0, 6.2832); cx.lineWidth = 1.2; cx.strokeStyle = 'rgba(' + col + ',' + ((1 - pr) * 0.5).toFixed(3) + ')'; cx.stroke();
            halo(z.name + (z.paused ? '  ❚❚' : '  ·  ' + z.contacts.length), c.x, c.y - 20, act ? '#dfb15b' : 'rgba(223,177,91,0.75)', 10.5, 'center');
        }
        // ---------- MİNİ RADAR EKRANI (PPI) ----------
        const sc = $('scope'), sx = sc.getContext('2d');
        (function () { const d = window.devicePixelRatio || 1; sc.width = 244 * d; sc.height = 244 * d; sc.style.width = '244px'; sc.style.height = '244px'; sx.setTransform(d, 0, 0, d, 0, 0); })();
        function drawScope(tNow) {
            if (!S.widgets || S.wcol.scope) return;
            const z = activeZone(), s = 244, c = s / 2, R = c - 18; sx.clearRect(0, 0, s, s);
            const col = z ? (z.paused ? '150,160,175' : z.contacts.length ? '255,82,82' : ACC_RGB) : ACC_RGB;
            const bg = sx.createRadialGradient(c, c, 0, c, c, R); bg.addColorStop(0, 'rgba(0,18,24,0.55)'); bg.addColorStop(1, 'rgba(0,8,12,0.85)');
            sx.beginPath(); sx.arc(c, c, R, 0, 6.2832); sx.fillStyle = bg; sx.fill();
            sx.lineWidth = 1; sx.strokeStyle = 'rgba(' + col + ',0.25)';
            [1 / 3, 2 / 3].forEach(f => { sx.beginPath(); sx.arc(c, c, R * f, 0, 6.2832); sx.stroke(); });
            sx.beginPath(); sx.moveTo(c - R, c); sx.lineTo(c + R, c); sx.moveTo(c, c - R); sx.lineTo(c, c + R); sx.stroke();
            sx.beginPath(); sx.arc(c, c, R, 0, 6.2832); sx.strokeStyle = 'rgba(' + col + ',0.6)'; sx.stroke();
            sx.font = '700 9px JetBrains Mono, monospace'; sx.textAlign = 'center'; sx.textBaseline = 'middle';
            for (let d = 0; d < 360; d += 30) {
                const a = rad(d - 90), card = { 0: 'K', 90: 'D', 180: 'G', 270: 'B' }[d];
                sx.beginPath(); sx.moveTo(c + Math.cos(a) * R, c + Math.sin(a) * R); sx.lineTo(c + Math.cos(a) * (R + 4), c + Math.sin(a) * (R + 4)); sx.strokeStyle = 'rgba(' + col + ',0.7)'; sx.stroke();
                if (card) { sx.fillStyle = '#dfb15b'; sx.fillText(card, c + Math.cos(a) * (R + 11), c + Math.sin(a) * (R + 11)); }
            }
            const ang = z ? z.angle : (tNow / 1000 / 4.5 * 360) % 360, n = 24, step = 70 / n;
            for (let i = 0; i < n; i++) {
                sx.beginPath(); sx.moveTo(c, c); sx.arc(c, c, R, rad(ang - 70 + i * step - 90), rad(ang - 70 + (i + 1) * step - 90)); sx.closePath();
                sx.fillStyle = 'rgba(' + col + ',' + (Math.pow((i + 1) / n, 2.2) * 0.4).toFixed(3) + ')'; sx.fill();
            }
            sx.beginPath(); sx.moveTo(c, c); sx.lineTo(c + Math.sin(rad(ang)) * R, c - Math.cos(rad(ang)) * R); sx.strokeStyle = 'rgba(' + col + ',0.95)'; sx.lineWidth = 1.6; sx.stroke(); sx.lineWidth = 1;
            if (!z) { sx.fillStyle = 'rgba(223,177,91,0.85)'; sx.fillText('ALAN SEÇ', c, c + 22); }
            else {
                const cos = Math.cos(rad(z.lat)), rMax = z.radius * 1.5, rr = R / 1.5;
                const xy = a => { const dx = (a.clng - z.lng) * 111.32 * cos, dy = (a.clat - z.lat) * 110.574; return { x: c + dx / rMax * R, y: c - dy / rMax * R, d: Math.hypot(dx, dy) }; };
                sx.beginPath(); sx.arc(c, c, rr, 0, 6.2832); sx.strokeStyle = 'rgba(' + col + ',0.95)'; sx.lineWidth = 1.4; sx.stroke(); sx.lineWidth = 1;
                sx.fillStyle = 'rgba(' + col + ',0.9)'; sx.textAlign = 'left'; sx.fillText(z.radius + ' KM', c + rr * 0.72 + 3, c - rr * 0.72 - 4);
                for (const id in AC) { if (z.inside.has(id)) continue; const p = xy(AC[id]); if (p.d > rMax) continue; sx.beginPath(); sx.arc(p.x, p.y, 1.6, 0, 6.2832); sx.fillStyle = 'rgba(' + col + ',0.35)'; sx.fill(); }
                z.approaching.forEach(ap => { const p = xy(ap.a); if (p.d > rMax) return; sx.beginPath(); sx.arc(p.x, p.y, 3.6, 0, 6.2832); sx.strokeStyle = '#ffab40'; sx.stroke(); });
                z.contacts.forEach(ct => {
                    const p = xy(ct.a), h = z.hits[ct.a.icao24] || 0, fade = h ? Math.max(0, 1 - (tNow - h) / 1000 / (PERIOD[S.sweep] || 4.5)) : 0;
                    sx.beginPath(); sx.arc(p.x, p.y, 6, 0, 6.2832); sx.fillStyle = 'rgba(' + col + ',' + (0.1 + 0.4 * fade).toFixed(2) + ')'; sx.fill();
                    sx.beginPath(); sx.arc(p.x, p.y, 2.8, 0, 6.2832); sx.fillStyle = 'rgba(255,255,255,' + (0.6 + 0.4 * fade).toFixed(2) + ')'; sx.fill();
                });
                if (selId && AC[selId]) { const p = xy(AC[selId]); if (p.d <= rMax) { sx.beginPath(); sx.arc(p.x, p.y, 8, 0, 6.2832); sx.strokeStyle = '#dfb15b'; sx.stroke(); } }
            }
            sx.beginPath(); sx.arc(c, c, 2.5, 0, 6.2832); sx.fillStyle = '#fff'; sx.fill(); sx.textAlign = 'start'; sx.textBaseline = 'alphabetic';
        }
        function drawVectors() {
            cx.lineWidth = 1; cx.strokeStyle = 'rgba(223,177,91,0.55)'; cx.beginPath();
            for (const id in AC) {
                const a = AC[id]; if (a.ground || a.velocity < 40 || a.el.style.display === 'none') continue;
                const p = P(a.clng, a.clat), q = P.apply(null, dest(a.clat, a.clng, a.heading, a.velocity * 0.514444 / 1000 * 60));
                cx.moveTo(p.x, p.y); cx.lineTo(q.x, q.y);
            }
            cx.stroke();
        }
        let lastTs = 0;
        function frame(ts) {
            requestAnimationFrame(frame);
            const dt = Math.min(0.1, (ts - lastTs) / 1000 || 0.016); lastTs = ts;
            cx.clearRect(0, 0, W, H);
            try { zones.forEach(z => drawZone(z, dt, ts)); if (S.vectors) drawVectors(); drawScope(ts); } catch (e) {}
        }
        requestAnimationFrame(frame);

        // ---------- ÖLÇÜM ARACI ----------
        let rPts = [], rMk = [], rLbl = null;
        function rulerClear() {
            rPts = []; rMk.forEach(m => m.remove()); rMk = []; if (rLbl) { rLbl.remove(); rLbl = null; }
            setSrc('ruler', 'ruler', emptyLine());
        }
        function rulerClick(ll) {
            if (rPts.length >= 2) rulerClear();
            rPts.push([ll.lng, ll.lat]);
            const el = document.createElement('div'); el.className = 'ruler-pt';
            rMk.push(new maplibregl.Marker({ element: el }).setLngLat(ll).addTo(map));
            if (rPts.length === 2) {
                const A = rPts[0], B = rPts[1], d = hav(A[1], A[0], B[1], B[0]), b = brg(A[1], A[0], B[1], B[0]), line = [];
                for (let i = 0; i <= 32; i++) line.push(dest(A[1], A[0], b, d * i / 32));
                setSrc('ruler', 'ruler', { type: 'Feature', geometry: { type: 'LineString', coordinates: line }, properties: {} });
                const txt = d.toFixed(1) + ' KM · ' + (d / 1.852).toFixed(1) + ' NM · ' + Math.round(b) + '°';
                const lel = document.createElement('div'); lel.className = 'ruler-lbl'; lel.textContent = txt;
                rLbl = new maplibregl.Marker({ element: lel }).setLngLat(line[16]).addTo(map);
                setTicker('ÖLÇÜM: ' + txt, 8000); setTool(null);
            } else setTicker('Ölçüm: ikinci noktayı seç...', 6000);
        }

        // ---------- ARAÇ MODLARI ----------
        function setTool(t) {
            tool = (tool === t) ? null : t;
            $('btn-spotter-mode').classList.toggle('spotter-active', tool === 'spotter');
            $('btn-ruler').classList.toggle('spotter-active', tool === 'ruler');
            map.getCanvas().style.cursor = tool ? 'crosshair' : '';
            if (tool === 'spotter') setTicker('SPOTTER MODU: Gözlem alanı kurmak için haritada bir noktaya tıkla (Esc: iptal)', 15000);
            if (tool === 'ruler') { rulerClear(); setTicker('ÖLÇÜM MODU: Başlangıç noktasını seç (Esc: iptal)', 15000); }
        }
        map.on('click', e => {
            if (tool === 'spotter') { zoneEkle(e.lngLat.lat, e.lngLat.lng); setTool(null); }
            else if (tool === 'ruler') rulerClick(e.lngLat);
            else if (selId) selectAircraft(null);
        });
        map.on('dblclick', e => { if (tool) return; e.preventDefault(); zoneEkle(e.lngLat.lat, e.lngLat.lng); });
        map.on('dragstart', () => { if (follow) { follow = false; $('btn-follow').classList.remove('on'); } });
        map.on('mousemove', e => { $('live-coords').textContent = e.lngLat.lat.toFixed(4) + ', ' + e.lngLat.lng.toFixed(4); });
        map.on('zoom', () => { $('live-zoom').textContent = map.getZoom().toFixed(1); });
        function updateScale() {
            const c = map.getCenter(), kmPer100 = 78271.517 * Math.cos(rad(c.lat)) / Math.pow(2, map.getZoom()) * 100 / 1000;
            const nice = [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000]; let n = nice[0]; nice.forEach(v => { if (v <= kmPer100) n = v; });
            $('sb-line').style.width = Math.max(10, n / kmPer100 * 100) + 'px'; $('sb-txt').textContent = n < 1 ? Math.round(n * 1000) + ' M' : n + ' KM';
        }
        map.on('move', updateScale); updateScale();
        map.on('rotate', () => { $('compass-ic').style.transform = 'rotate(' + (-map.getBearing()) + 'deg)'; });

        // ---------- HAVALİMANLARI ----------
        const AIRPORTS = [
            ['LTFM', 'İstanbul Havalimanı', 41.2753, 28.7519], ['LTFJ', 'Sabiha Gökçen', 40.8986, 29.3092], ['LTBA', 'İstanbul Atatürk', 40.9769, 28.8146],
            ['LTAC', 'Ankara Esenboğa', 40.1281, 32.9951], ['LTBJ', 'İzmir Adnan Menderes', 38.2924, 27.1570], ['LTAI', 'Antalya', 36.8987, 30.8005],
            ['LTFE', 'Milas-Bodrum', 37.2506, 27.6643], ['LTBS', 'Dalaman', 36.7131, 28.7925], ['LTAF', 'Adana Şakirpaşa', 36.9822, 35.2804],
            ['LTAU', 'Kayseri Erkilet', 38.7704, 35.4954], ['LTAZ', 'Nevşehir Kapadokya', 38.7719, 34.5345], ['LTCG', 'Trabzon', 40.9951, 39.7897],
            ['LTCE', 'Erzurum', 39.9565, 41.1702], ['LTCD', 'Erzincan', 39.7102, 39.5270], ['LTAJ', 'Gaziantep Oğuzeli', 36.9472, 37.4787],
            ['LTCC', 'Diyarbakır', 37.8939, 40.2010], ['LTAN', 'Konya', 37.9791, 32.5619], ['LTFG', 'Gazipaşa-Alanya', 36.2992, 32.3014],
            ['LTCH', 'Şanlıurfa GAP', 37.4456, 38.8470], ['LTAR', 'Sivas Nuri Demirağ', 39.8138, 36.9035], ['LTCK', 'Malatya', 38.4353, 38.0910]
        ].map(a => ({ icao: a[0], name: a[1], lat: a[2], lng: a[3], mk: null, on: false }));
        function airportsApply() {
            AIRPORTS.forEach((ap, i) => {
                if (S.airports) {
                    if (!ap.mk) {
                        const el = document.createElement('div'); el.className = 'apt'; el.innerHTML = '<b></b><span>' + ap.icao + '</span>';
                        const pop = new maplibregl.Popup({ offset: 14, closeButton: false }).setHTML('<div class="pp-title">' + ap.icao + ' — ' + ap.name + '</div><div>' + ap.lat.toFixed(4) + ', ' + ap.lng.toFixed(4) +
                            '</div><div class="pp-btns"><button class="mini-action-btn" data-act="apZone" data-i="' + i + '">ALAN KUR</button><button class="mini-action-btn" data-act="apGo" data-i="' + i + '">YAKINLAŞ</button></div>');
                        ap.mk = new maplibregl.Marker({ element: el }).setLngLat([ap.lng, ap.lat]).setPopup(pop);
                    }
                    if (!ap.on) { ap.mk.addTo(map); ap.on = true; }
                } else if (ap.on) { ap.mk.remove(); ap.on = false; }
            });
        }

        // ---------- ARAMA ----------
        function konumAra() {
            const q = $('search-input').value.trim(); if (!q) return;
            const lq = q.toLowerCase(), hit = Object.values(AC).find(a => a.callsign.toLowerCase() === lq || a.icao24 === lq);
            if (hit) { selectAircraft(hit.icao24, true); setTicker('Uçak bulundu: ' + callOf(hit)); return; }
            setTicker('Konum aranıyor: ' + q);
            fetch('https://nominatim.openstreetmap.org/search?format=json&q=' + encodeURIComponent(q)).then(r => r.json()).then(d => {
                if (d && d.length) {
                    const lat = parseFloat(d[0].lat), lon = parseFloat(d[0].lon);
                    map.flyTo({ center: [lon, lat], zoom: 10.5 }); lastSearch = { lat, lng: lon, name: d[0].display_name.split(',')[0].toUpperCase().substr(0, 18) };
                    $('sr-text').textContent = d[0].display_name.substr(0, 48) + '…'; $('search-result').classList.add('show');
                    setTicker('Konum bulundu: ' + d[0].display_name);
                } else { $('search-result').classList.remove('show'); setTicker('Konum veya uçak bulunamadı.'); }
            }).catch(() => setTicker('Arama servisi hatası.'));
        }
        $('search-input').addEventListener('keyup', e => { if (e.key === 'Enter') konumAra(); });
        $('watch-in').addEventListener('keyup', e => { if (e.key === 'Enter') ACT.wAdd(); });

        // ---------- UÇAK LİSTESİ ----------
        function renderAcList() {
            const z = activeZone(), sort = $('ac-sort').value;
            let list = Object.values(AC).filter(pass);
            list.forEach(a => { a._d = z ? hav(z.lat, z.lng, a.clat, a.clng) : 0; });
            const by = { dist: (a, b) => a._d - b._d, alt: (a, b) => b.altitude - a.altitude, spd: (a, b) => b.velocity - a.velocity, call: (a, b) => callOf(a).localeCompare(callOf(b)) };
            list.sort(by[z || sort !== 'dist' ? sort : 'alt'] || by.alt);
            $('ac-list-count').textContent = list.length + ' / ' + Object.keys(AC).length;
            $('ac-list').innerHTML = list.slice(0, 80).map(a => '<div class="ac-row" data-act="acRow" data-id="' + a.icao24 + '"><span class="dotc" style="background:' + renk(a) + '"></span><span><b>' + esc(callOf(a)) + '</b><i>' + esc(tipTag(a) + a.country) + '</i></span>' +
                '<span class="r1">' + (z && sort === 'dist' ? a._d.toFixed(0) + ' KM' : fSpd(a.velocity)) + '</span><span class="r2">' + fAlt(a.altitude) + '</span></div>').join('') || '<div class="empty">Filtreye uyan uçak yok.</div>';
        }
        function applyFilter() { for (const id in AC) AC[id].el.style.display = pass(AC[id]) ? '' : 'none'; updateTrailsAll(); if (activeTab === 'ac') renderAcList(); }
        $('ac-q').addEventListener('input', e => { F.q = e.target.value.trim(); applyFilter(); });
        $('ac-sort').addEventListener('change', renderAcList);

        // ---------- VERİ ÇEKME ----------
        let fetching = false, lastOk = 0, fetchTimer = null;
        function schedule() { clearTimeout(fetchTimer); fetchTimer = setTimeout(() => radarTaramasi(), S.refresh * 1000); }
        async function radarTaramasi(manual) {
            if (fetching) return;
            if (paused && !manual) { schedule(); return; }
            fetching = true; $('btn-refresh').classList.add('spin');
            try {
                const res = await (await fetch('/api/flights')).json();
                const st = $('auth-status'); st.textContent = res.auth_mode || 'HAZIR'; st.className = res.ok ? 'm-live' : 'm-warn';
                $('s-mode').textContent = res.auth_mode || '—'; $('s-credit').textContent = res.remaining != null ? res.remaining : '—';
                if (res.flights && res.flights.length) { ingest(res.flights, (res.data_age || 0) + (res.age || 0)); lastOk = Date.now(); }
                else if (res.ok) { ingest([], 0); lastOk = Date.now(); }
                if (!res.ok && res.stale) setTicker('Veri kaynağı yanıt vermiyor, son bilinen konumlar gösteriliyor.', 6000);
            } catch (e) { $('auth-status').textContent = 'BAĞLANTI HATASI'; $('auth-status').className = 'm-warn'; }
            fetching = false; $('btn-refresh').classList.remove('spin'); schedule();
        }

        // ---------- AYARLAR ----------
        function applySettings() {
            document.querySelectorAll('[data-set]').forEach(el => {
                const k = el.dataset.set; if (el.type === 'checkbox') el.checked = !!S[k]; else el.value = S[k];
            });
            const ac = ACC[S.accent] || ACC.cyan; ACC_RGB = ac.join(',');
            document.documentElement.style.setProperty('--cyan', '#' + ac.map(v => v.toString(16).padStart(2, '0')).join(''));
            document.documentElement.style.setProperty('--cyan-rgb', ACC_RGB);
            $('widgets').classList.toggle('off', !S.widgets); $('btn-widgets').classList.toggle('active', S.widgets); $('btn-vectors').classList.toggle('active', S.vectors);
            document.querySelectorAll('.wdg').forEach(w => w.classList.toggle('col', !!S.wcol[w.dataset.w]));
            document.body.classList.toggle('show-labels', S.labels);
            $('btn-labels').classList.toggle('active', S.labels); $('btn-trails').classList.toggle('active', S.trails);
            $('btn-airports').classList.toggle('active', S.airports); $('btn-terminator').classList.toggle('active', S.terminator);
            $('btn-mute').textContent = 'SES: ' + (S.sound ? 'AÇIK' : 'KAPALI'); $('btn-mute').classList.toggle('active', S.sound);
            document.querySelectorAll('[data-act="sweep"]').forEach(b => b.classList.toggle('on', b.dataset.v === S.sweep));
            $('chip-ground').classList.toggle('on', S.hideGround);
            if (map.getLayer('night-layer')) {
                map.setPaintProperty('night-layer', 'fill-opacity', S.terminator ? 0.42 : 0);
                map.setPaintProperty('night-border', 'line-opacity', S.terminator ? 0.5 : 0);
            }
            airportsApply(); updateTrailsAll(); heatApply();
        }
        document.addEventListener('change', e => {
            const el = e.target;
            if (el.dataset && el.dataset.set) {
                const k = el.dataset.set; S[k] = el.type === 'checkbox' ? el.checked : (typeof DEF[k] === 'number' ? parseInt(el.value, 10) : el.value);
                if (k === 'refresh') schedule();
                if (k === 'hideGround') applyFilter();
                save(); applySettings();
            }
        });
        document.addEventListener('input', e => {
            const el = e.target;
            if (el.dataset && el.dataset.zr) {
                const z = zones.find(x => x.id === el.dataset.zr); if (!z) return;
                z.radius = parseInt(el.value, 10); $('zc-km-' + z.id).textContent = z.radius + ' KM'; save();
            }
            if (el.dataset && el.dataset.zname) {
                const z = zones.find(x => x.id === el.dataset.zname); if (z) { z.name = el.value.trim() || 'ALAN'; save(); }
            }
        });

        // ---------- EYLEMLER (tüm tuşlar) ----------
        const ACT = {
            spotter: () => setTool('spotter'),
            ruler: () => setTool('ruler'),
            locate: () => {
                if (!navigator.geolocation) { toast('Tarayıcın konum özelliğini desteklemiyor.', 'info'); return; }
                setTicker('Konum alınıyor...');
                navigator.geolocation.getCurrentPosition(p => {
                    map.flyTo({ center: [p.coords.longitude, p.coords.latitude], zoom: 9 });
                    zoneEkle(p.coords.latitude, p.coords.longitude, 'KONUMUM');
                }, () => toast('Konum izni verilmedi. Tarayıcı ayarlarından izin verebilirsin.', 'info'), { timeout: 10000 });
            },
            center: () => map.flyTo({ center: [35.0, 39.0], zoom: 4.8, pitch: 10, bearing: 0 }),
            terminator: () => { S.terminator = !S.terminator; save(); applySettings(); },
            labels: () => { S.labels = !S.labels; save(); applySettings(); },
            trails: () => { S.trails = !S.trails; save(); applySettings(); },
            airports: () => { S.airports = !S.airports; save(); applySettings(); },
            pause: () => {
                paused = !paused; pausedAt = Date.now(); $('btn-pause').classList.toggle('spotter-active', paused);
                if (!paused) { clearTimeout(fetchTimer); radarTaramasi(true); }
                setTicker(paused ? 'Canlı akış duraklatıldı. Sürdürmek için Boşluk tuşuna bas.' : 'Canlı akış sürdürülüyor...');
            },
            refresh: () => { clearTimeout(fetchTimer); radarTaramasi(true); },
            clear: () => {
                for (const id in AC) AC[id].trail = [AC[id].trail[AC[id].trail.length - 1]].filter(Boolean);
                updateTrailsAll(); setSrc('trail-sel', 'trailSel', emptyLine()); rulerClear(); setTicker('İzler ve ölçüm temizlendi.');
            },
            full: () => { if (!document.fullscreenElement) document.documentElement.requestFullscreen(); else document.exitFullscreen(); },
            help: () => $('help-modal').classList.add('show'),
            helpClose: () => $('help-modal').classList.remove('show'),
            panel: () => {
                const p = $('main-panel'); p.classList.toggle('hidden'); $('btn-panel-toggle').classList.toggle('active', !p.classList.contains('hidden'));
            },
            mute: () => { S.sound = !S.sound; save(); applySettings(); if (S.sound) beep('info'); },
            proj: b => {
                if (!HAS_GLOBE) { toast('Bu harita sürümü 3D küre desteklemiyor.', 'info'); return; }
                curProj = b.dataset.v; try { map.setProjection({ type: curProj }); } catch (e) { toast('Projeksiyon değiştirilemedi.', 'info'); return; } $('btn-3d').classList.toggle('active', curProj === 'globe'); $('btn-2d').classList.toggle('active', curProj === 'mercator'); },
            base: b => {
                const m = b.dataset.v; map.setStyle(m === 'dark' ? darkStyle : satStyle);
                $('btn-map').classList.toggle('active', m === 'dark'); $('btn-sat').classList.toggle('active', m === 'sat');
            },
            zoomIn: () => map.zoomIn(), zoomOut: () => map.zoomOut(),
            north: () => map.easeTo({ bearing: 0, pitch: 0 }),
            deselect: () => selectAircraft(null),
            follow: () => { if (!selId) return; follow = !follow; $('btn-follow').classList.toggle('on', follow); setTicker(follow ? 'Takip modu açık: harita uçağı izliyor (haritayı sürüklersen kapanır).' : 'Takip modu kapalı.'); },
            copy: () => {
                const a = AC[selId]; if (!a) return;
                const t = callOf(a) + ' ' + a.icao24.toUpperCase() + ' ' + a.clat.toFixed(4) + ',' + a.clng.toFixed(4) + ' ' + fAlt(a.altitude) + ' ' + fSpd(a.velocity);
                (navigator.clipboard ? navigator.clipboard.writeText(t) : Promise.reject()).then(() => toast('Kopyalandı: ' + t, 'info', 3500)).catch(() => toast('Kopyalama izni yok.', 'info'));
            },
            zoneHere: () => { const a = AC[selId]; if (a) zoneEkle(a.clat, a.clng, callOf(a).substr(0, 10) + ' ALANI'); },
            emergGo: b => { if (b.dataset.id && AC[b.dataset.id]) selectAircraft(b.dataset.id, true); },
            zoneSel: b => setActive(b.dataset.id),
            zoneFocus: b => { const z = zones.find(x => x.id === b.dataset.id); if (z) { setActive(z.id); zoneFocus(z); } },
            zonePause: b => { const z = zones.find(x => x.id === b.dataset.id); if (z) { z.paused = !z.paused; renderZones(); save(); } },
            zoneDel: b => zoneSil(b.dataset.id),
            sweep: b => { S.sweep = b.dataset.v; save(); applySettings(); },
            acRow: b => selectAircraft(b.dataset.id, true),
            tab: b => {
                activeTab = b.dataset.tab;
                document.querySelectorAll('.tab').forEach(t => t.classList.toggle('active', t.dataset.tab === activeTab));
                document.querySelectorAll('.tab-body').forEach(t => t.classList.toggle('active', t.id === 'tab-' + activeTab));
                if (activeTab === 'log') { unread = 0; $('bd-log').style.display = 'none'; }
                if (activeTab === 'ac') renderAcList();
            },
            chipAlt: b => {
                F.alt = b.dataset.v;
                document.querySelectorAll('[data-act="chipAlt"]').forEach(x => x.classList.toggle('on', x === b)); applyFilter();
            },
            hideGround: () => { S.hideGround = !S.hideGround; save(); applySettings(); applyFilter(); },
            search: () => konumAra(),
            searchZone: () => { if (lastSearch) zoneEkle(lastSearch.lat, lastSearch.lng, lastSearch.name); },
            csv: () => {
                if (!EVENTS.length) { toast('Kaydedilecek olay yok.', 'info'); return; }
                const rows = ['Zaman (UTC);Tür;Alan;Çağrı kodu;Açıklama'].concat(EVENTS.slice().reverse().map(e => [e.t.toISOString(), e.type, e.zone, e.call, '"' + e.text.replace(/"/g, '""') + '"'].join(';')));
                const url = URL.createObjectURL(new Blob(['\ufeff' + rows.join('\n')], { type: 'text/csv;charset=utf-8' }));
                const a = document.createElement('a'); a.href = url; a.download = 'goksel-olaylar.csv'; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
            },
            clearLog: () => { EVENTS.length = 0; renderEvents(); },
            resetAll: () => {
                if (!confirm('Tüm gözlem alanları ve ayarlar silinip varsayılana dönecek. Emin misin?')) return;
                try { localStorage.removeItem(LS); } catch (e) {}
                zones.slice().forEach(z => zoneSil(z.id)); Object.assign(S, DEF); S.wcol = {}; WATCH = []; renderNotes(); restyleAll(); zoneSeq = 0; applySettings(); schedule(); toast('Sistem varsayılan ayarlara döndürüldü.', 'info');
            },
            vectors: () => { S.vectors = !S.vectors; save(); applySettings(); },
            widgets: () => { S.widgets = !S.widgets; save(); applySettings(); },
            wToggle: b => { const k = b.dataset.w; S.wcol[k] = !S.wcol[k]; save(); applySettings(); if (!S.wcol[k] && k === 'stats') updateStats(); },
            testAlarm: () => { beep('enter'); toast('TEST: Alarm sesi ve bildirimler çalışıyor.', 'enter'); say('Alarm testi. Sistem çalışıyor.', true); },
            watch: () => {
                const a = AC[selId]; if (!a) return; const h = a.icao24.toUpperCase(), i = WATCH.indexOf(h);
                if (i >= 0) { WATCH.splice(i, 1); toast(callOf(a) + ' izleme listesinden çıkarıldı.', 'info', 3500); }
                else { WATCH.push(h); toast('★ ' + callOf(a) + ' izleme listesine eklendi.', 'watch', 3500); }
                save(); renderNotes(); restyleAll(); updateCard();
            },
            wAdd: () => {
                const v = $('watch-in').value.trim().toUpperCase(); if (!v) return;
                if (WATCH.indexOf(v) < 0) WATCH.push(v); $('watch-in').value = ''; save(); renderNotes(); restyleAll();
                const hit = Object.values(AC).filter(a => matchWatch(a)).length; toast('★ ' + v + ' izleme listesine eklendi' + (hit ? ' (şu an ' + hit + ' eşleşme havada).' : '.'), 'watch', 4000);
            },
            wDel: b => { WATCH.splice(+b.dataset.i, 1); save(); renderNotes(); restyleAll(); },
            note: () => {
                const a = AC[selId]; if (!a) return; const t = prompt('Gözlem notu (isteğe bağlı):', ''); if (t === null) return;
                NOTES.unshift({ time: new Date().toLocaleString('tr-TR'), iso: new Date().toISOString(), call: callOf(a), icao: a.icao24.toUpperCase(), country: a.country,
                    alt: fAlt(a.altitude), spd: fSpd(a.velocity), pos: a.clat.toFixed(3) + ', ' + a.clng.toFixed(3), note: t.trim() });
                saveNotes(); renderNotes(); toast('Gözlem defterine eklendi: ' + callOf(a), 'info', 3500);
            },
            noteDel: b => { NOTES.splice(+b.dataset.i, 1); saveNotes(); renderNotes(); },
            noteClear: () => { if (NOTES.length && confirm('Tüm gözlem defteri kayıtları silinsin mi?')) { NOTES = []; saveNotes(); renderNotes(); } },
            noteCsv: () => {
                if (!NOTES.length) { toast('Defterde kayıt yok.', 'info'); return; }
                download('goksel-defter.csv', ['Zaman (UTC);Çağrı kodu;ICAO24;Ülke;İrtifa;Hız;Konum;Not'].concat(NOTES.slice().reverse().map(n =>
                    [n.iso, n.call, n.icao, n.country, n.alt, n.spd, '"' + n.pos + '"', '"' + (n.note || '').replace(/"/g, '""') + '"'].join(';'))).join('\n'));
            },
            acCsv: () => {
                const rows = ['Çağrı kodu;ICAO24;Ülke;Enlem;Boylam;İrtifa (ft);Hız (kt);Yön;Dikey hız (ft/dk);Squawk;Yerde'].concat(Object.values(AC).filter(pass).map(a =>
                    [callOf(a), a.icao24, a.country, a.clat.toFixed(5), a.clng.toFixed(5), a.altitude, a.velocity, a.heading, a.vrate, a.squawk, a.ground ? 'E' : 'H'].join(';')));
                download('goksel-ucaklar.csv', rows.join('\n'));
            },
            fr24: () => {
                const a = AC[selId]; if (!a) return;
                window.open(a.callsign !== 'N/A' ? 'https://www.flightradar24.com/' + encodeURIComponent(a.callsign.toLowerCase()) : 'https://opensky-network.org/aircraft-profile?icao24=' + a.icao24, '_blank', 'noopener');
            },
            photo: () => { const a = AC[selId]; if (a) window.open('https://www.planespotters.net/hex/' + a.icao24.toUpperCase(), '_blank', 'noopener'); },
            heat: () => { S.heat = !S.heat; save(); applySettings(); },
            cinema: () => {
                const on = document.body.classList.toggle('cinema'); $('btn-cinema').classList.toggle('active', on);
                if (on) toast('Sinematik mod açık — çıkmak için C veya Esc', 'info', 3500);
            },
            tour: () => {
                if (tourT) { clearInterval(tourT); tourT = null; $('btn-tour').classList.remove('spotter-active'); toast('Oto gezi kapatıldı.', 'info', 3000); return; }
                $('btn-tour').classList.add('spotter-active'); toast('Oto gezi: her 15 saniyede başka bir uçağa geçilir (tekrar bas: durdur).', 'info', 4500);
                tourStep(); tourT = setInterval(tourStep, 15000);
            },
            goCity: b => { const c = CITIES[+b.dataset.i]; map.flyTo({ center: [c[2], c[1]], zoom: 9, pitch: 0 }); setTicker(c[0] + ' üzerine gidiliyor...'); },
            apZone: b => { const ap = AIRPORTS[+b.dataset.i]; zoneEkle(ap.lat, ap.lng, ap.icao); ap.mk.getPopup().remove(); },
            apGo: b => { const ap = AIRPORTS[+b.dataset.i]; map.flyTo({ center: [ap.lng, ap.lat], zoom: 11 }); ap.mk.getPopup().remove(); }
        };
        document.addEventListener('click', e => {
            const b = e.target.closest('[data-act]'); if (!b) return;
            const f = ACT[b.dataset.act]; if (f) { audio(); f(b, e); }
        });

        // ---------- KLAVYE ----------
        document.addEventListener('keydown', e => {
            const tg = document.activeElement && document.activeElement.tagName;
            if (e.key === 'Escape') {
                if ($('help-modal').classList.contains('show')) { ACT.helpClose(); return; }
                if (document.body.classList.contains('cinema')) { ACT.cinema(); return; }
                if (tool) { setTool(tool); return; }
                if (selId) { selectAircraft(null); return; }
                if (tg === 'INPUT') document.activeElement.blur(); return;
            }
            if (tg === 'INPUT' || tg === 'SELECT' || tg === 'TEXTAREA' || e.ctrlKey || e.metaKey || e.altKey) return;
            const k = e.key.toLowerCase();
            const map2 = { s: 'spotter', o: 'ruler', g: 'locate', r: 'center', t: 'terminator', l: 'labels', i: 'trails', a: 'airports', y: 'refresh', x: 'clear', f: 'full',
                           p: 'panel', m: 'mute', v: 'vectors', w: 'widgets', b: 'note', u: 'watch', n: 'north', k: 'follow', h: 'heat', c: 'cinema', e: 'tour', '?': 'help', '+': 'zoomIn', '=': 'zoomIn', '-': 'zoomOut' };
            if (k === ' ') { e.preventDefault(); ACT.pause(); return; }
            if (k === 'z') { zoneFocus(); return; }
            if (k === '1') ACT.proj({ dataset: { v: 'globe' } }); else if (k === '2') ACT.proj({ dataset: { v: 'mercator' } });
            else if (k === '3') ACT.base({ dataset: { v: 'dark' } }); else if (k === '4') ACT.base({ dataset: { v: 'sat' } });
            else if (map2[k] || map2[e.key]) ACT[map2[k] || map2[e.key]]();
        });

        // ---------- SAAT VE DÖNGÜLER ----------
        function zulu() { const n = Date.now(); $('zulu-clock').textContent = new Date(n).toISOString().substr(11, 8); $('trt-clock').textContent = new Date(n + 3 * 3600000).toISOString().substr(11, 8); }
        setInterval(zulu, 1000); zulu();
        setInterval(tickPositions, 500);
        setInterval(analyze, 1000);

        // ---------- AÇILIŞ ANİMASYONU ----------
        function introBaslat() {
            const root = $('intro');
            if (!root) return;
            const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
            if (!S.intro || reduce) { root.remove(); return; }

            const cvI = $('intro-canvas'), g = cvI.getContext('2d');
            const T_WELCOME = 2.4, T_END = 8.5;
            const BOOT = [[0.4, 'ÇEKİRDEK BAŞLATILDI'], [1.1, 'HARİTA MOTORU YÜKLENİYOR'], [1.9, 'OPENSKY AĞINA BAĞLANILIYOR'], [3.0, '#N'], [4.6, 'RADAR SENSÖRLERİ KALİBRE EDİLDİ'], [6.0, 'SİSTEM HAZIR']];
            { const hr = new Date().getHours(); $('intro-hello').textContent = hr < 5 ? 'İYİ GECELER' : hr < 12 ? 'GÜNAYDIN' : hr < 18 ? 'İYİ GÜNLER' : 'İYİ AKŞAMLAR'; }
            const cl = v => Math.max(0, Math.min(1, v)), ie = v => 1 - Math.pow(1 - v, 3);

            // Açılıştan sonra sırayla görünecek bölümler
            const SEQ = [['.top-header'], ['.left-toolbar', 2800], ['.wdg[data-w="scope"]'], ['.wdg[data-w="wx"]'], ['.wdg[data-w="stats"]'],
                         ['#main-panel'], ['.bottom-left-hud'], ['.bottom-right-nav'], ['.bottom-bar']];
            SEQ.forEach(s => document.querySelectorAll(s[0]).forEach(el => el.classList.add('rv-wait')));
            document.querySelectorAll('.left-toolbar > *').forEach((el, i) => el.style.setProperty('--i', i));
            document.body.classList.add('intro-run');

            // Harita yavaşça yaklaşır
            map.jumpTo({ zoom: 3.7 });
            map.easeTo({ zoom: 4.8, duration: (T_END + 0.8) * 1000, easing: v => 1 - Math.pow(1 - v, 2) });

            // Rotalar (birim daire koordinatları) ve üzerlerindeki uçaklar
            const A = (d, r) => ({ x: Math.sin(rad(d)) * (r || 1), y: -Math.cos(rad(d)) * (r || 1) });
            const HA = { x: -0.32, y: -0.22 }, HB = { x: 0.12, y: 0.18 };
            const CALLS = ['THY41', 'PGT2208', 'SXS7Q', 'AJA312', 'UAE122', 'QTR17', 'DLH69Y', 'AFR1590', 'THY1893', 'RYR5517', 'WZZ4102', 'ETD88', 'KLM1651', 'FDB743', 'BAW108', 'AEE654', 'MSR725', 'THY7'];
            const COLS = ['#ffea00', '#ff9100', '#00e5ff'];
            const ROUTES = [
                [A(292), A(118)], [A(18), A(198)], [A(248), A(52)], [A(158), A(338)],
                [HA, A(96)], [HA, A(165)], [HA, A(335)], [HB, A(22)], [HB, A(252)], [HB, A(130)]
            ].map((r, i) => ({
                a: r[0], b: r[1], t0: 0.8 + i * 0.28, sp: 0.045 + (i % 4) * 0.012,
                pl: [0, 1].map(k => ({ o: (i * 0.37 + k * 0.5) % 1, dir: k ? -1 : 1, ph: i * 1.3 + k * 2.6, col: COLS[(i + k) % 3], call: CALLS[(i * 2 + k) % CALLS.length] }))
            }));
            const PLANE_PATH = new Path2D('M21 16v-2l-8-5V3.5c0-.83-.67-1.5-1.5-1.5S10 2.67 10 3.5V9l-8 5v2l8-2.5V19l-2 1.5V22l3.5-1 3.5 1v-1.5L13 19v-5.5l8 2.5z');

            let w = 0, h = 0, t0 = performance.now(), done = false, raf = 0, welcomed = false;
            function size() {
                const d = window.devicePixelRatio || 1; w = innerWidth; h = innerHeight;
                cvI.width = w * d; cvI.height = h * d; g.setTransform(d, 0, 0, d, 0, 0);
            }
            size(); window.addEventListener('resize', size);

            function frame(now) {
                raf = requestAnimationFrame(frame);
                const t = Math.max(0, (now - t0) / 1000);
                const cx0 = w / 2, cy0 = h * 0.42, R = Math.min(w * 0.43, h * 0.345), pr = ie(cl(t / 1.6)), Rp = R * pr;
                g.globalCompositeOperation = 'source-over'; g.clearRect(0, 0, w, h);

                // karanlık perde ve radar dairesinin içinde görünen harita
                g.fillStyle = 'rgba(3,4,7,0.9)'; g.fillRect(0, 0, w, h);
                g.globalCompositeOperation = 'destination-out';
                const hg = g.createRadialGradient(cx0, cy0, Rp * 0.85, cx0, cy0, Rp * 1.03 + 0.5);
                hg.addColorStop(0, 'rgba(0,0,0,0.86)'); hg.addColorStop(1, 'rgba(0,0,0,0)');
                g.fillStyle = hg; g.beginPath(); g.arc(cx0, cy0, Rp * 1.03 + 0.5, 0, 6.2832); g.fill();
                g.globalCompositeOperation = 'source-over';

                // silik ızgara
                g.strokeStyle = 'rgba(' + ACC_RGB + ',0.035)'; g.lineWidth = 1; g.beginPath();
                for (let x = cx0 % 56; x < w; x += 56) { g.moveTo(x, 0); g.lineTo(x, h); }
                for (let y = cy0 % 56; y < h; y += 56) { g.moveTo(0, y); g.lineTo(w, y); }
                g.stroke();

                // mesafe halkaları
                [0.25, 0.5, 0.75, 1].forEach((f, i) => {
                    const p = ie(cl((t - 0.15 - i * 0.18) / 1)); if (p <= 0) return;
                    g.beginPath(); g.arc(cx0, cy0, R * f * p, 0, 6.2832);
                    g.setLineDash(f === 1 ? [] : [2, 6]); g.lineWidth = f === 1 ? 1.8 : 1;
                    g.strokeStyle = 'rgba(' + ACC_RGB + ',' + (f === 1 ? 0.9 : 0.3) + ')';
                    g.shadowColor = 'rgba(' + ACC_RGB + ',1)'; g.shadowBlur = f === 1 ? 14 : 0; g.stroke(); g.shadowBlur = 0;
                });
                g.setLineDash([]);
                // artı çizgisi ve derece ölçeği
                g.strokeStyle = 'rgba(' + ACC_RGB + ',0.2)'; g.lineWidth = 1; g.beginPath();
                g.moveTo(cx0 - Rp, cy0); g.lineTo(cx0 + Rp, cy0); g.moveTo(cx0, cy0 - Rp); g.lineTo(cx0, cy0 + Rp); g.stroke();
                g.strokeStyle = 'rgba(' + ACC_RGB + ',0.7)'; g.beginPath();
                for (let d = 0; d < 360; d += 10) {
                    const big = d % 30 === 0, s = Math.sin(rad(d)), c = -Math.cos(rad(d)), k2 = big ? 1.06 : 1.03;
                    g.moveTo(cx0 + s * Rp, cy0 + c * Rp); g.lineTo(cx0 + s * Rp * k2, cy0 + c * Rp * k2);
                }
                g.stroke();
                if (t > 1) {
                    g.font = '700 11px JetBrains Mono, monospace'; g.textAlign = 'center'; g.textBaseline = 'middle';
                    g.fillStyle = 'rgba(223,177,91,' + cl((t - 1) / 0.8) + ')';
                    [['K', 0], ['D', 90], ['G', 180], ['B', 270]].forEach(l => g.fillText(l[0], cx0 + Math.sin(rad(l[1])) * R * 1.14, cy0 - Math.cos(rad(l[1])) * R * 1.14));
                    g.textBaseline = 'alphabetic';
                }

                // tarama ışını
                const swA = cl((t - 0.3) / 0.6), ang = ((t - 0.3) * 115 % 360 + 360) % 360;
                if (swA > 0) {
                    const n = 30, step = 75 / n;
                    for (let i = 0; i < n; i++) {
                        g.beginPath(); g.moveTo(cx0, cy0); g.arc(cx0, cy0, Rp, rad(ang - 75 + i * step - 90), rad(ang - 75 + (i + 1) * step - 90)); g.closePath();
                        g.fillStyle = 'rgba(' + ACC_RGB + ',' + (Math.pow((i + 1) / n, 2.2) * 0.4 * swA).toFixed(3) + ')'; g.fill();
                    }
                    g.beginPath(); g.moveTo(cx0, cy0); g.lineTo(cx0 + Math.sin(rad(ang)) * Rp, cy0 - Math.cos(rad(ang)) * Rp);
                    g.lineWidth = 2; g.strokeStyle = 'rgba(' + ACC_RGB + ',' + (0.95 * swA).toFixed(2) + ')'; g.shadowColor = 'rgba(' + ACC_RGB + ',1)'; g.shadowBlur = 12; g.stroke(); g.shadowBlur = 0;
                }

                // rotalar ve üzerinde yanıp sönen uçaklar
                ROUTES.forEach(r => {
                    const p = ie(cl((t - r.t0) / 1.3)); if (p <= 0) return;
                    const X = u => cx0 + (r.a.x + (r.b.x - r.a.x) * u) * R, Y = u => cy0 + (r.a.y + (r.b.y - r.a.y) * u) * R;
                    g.setLineDash([5, 6]); g.lineDashOffset = -t * 8; g.lineWidth = 1.1; g.strokeStyle = 'rgba(' + ACC_RGB + ',0.42)';
                    g.beginPath(); g.moveTo(X(0), Y(0)); g.lineTo(X(p), Y(p)); g.stroke(); g.setLineDash([]); g.lineDashOffset = 0;
                    g.beginPath(); g.arc(X(0), Y(0), 2.4, 0, 6.2832); g.fillStyle = 'rgba(223,177,91,0.9)'; g.fill();
                    if (p < 1) {
                        g.beginPath(); g.arc(X(p), Y(p), 3, 0, 6.2832); g.fillStyle = '#fff'; g.shadowColor = 'rgba(' + ACC_RGB + ',1)'; g.shadowBlur = 12; g.fill(); g.shadowBlur = 0;
                    }
                    const ramp = cl((t - r.t0 - 1.2) / 1.5); if (ramp <= 0) return;
                    r.pl.forEach(pl => {
                        const u = (((pl.o + pl.dir * r.sp * (t - r.t0)) % 1) + 1) % 1, x = X(u), y = Y(u);
                        const hd = Math.atan2((r.b.x - r.a.x) * pl.dir, -(r.b.y - r.a.y) * pl.dir);
                        const brg = (deg(Math.atan2(x - cx0, -(y - cy0))) + 360) % 360, diff = (ang - brg + 360) % 360;
                        const blink = Math.pow(0.5 + 0.5 * Math.sin(t * 1.3 + pl.ph), 1.6), flash = diff < 70 ? Math.pow(1 - diff / 70, 2) * 0.55 : 0;
                        const al = Math.min(1, blink * 0.85 + flash * swA) * ramp; if (al < 0.02) return;
                        g.save(); g.translate(x, y); g.globalAlpha = al;
                        g.beginPath(); g.arc(0, 0, 11 + (1 - blink) * 5, 0, 6.2832); g.lineWidth = 1; g.strokeStyle = 'rgba(' + ACC_RGB + ',0.55)'; g.stroke();
                        g.font = '600 8.5px JetBrains Mono, monospace'; g.textAlign = 'left'; g.lineWidth = 3; g.strokeStyle = 'rgba(3,4,7,0.85)';
                        g.strokeText(pl.call, 14, -10); g.fillStyle = 'rgba(230,237,243,0.9)'; g.fillText(pl.call, 14, -10);
                        g.rotate(hd); g.scale(15 / 24, 15 / 24); g.translate(-12, -12);
                        g.fillStyle = pl.col; g.shadowColor = pl.col; g.shadowBlur = 10; g.fill(PLANE_PATH);
                        g.restore();
                    });
                });
                // merkez
                g.beginPath(); g.arc(cx0, cy0, 2.6, 0, 6.2832); g.fillStyle = '#fff'; g.fill();

                // radar vuruşu: merkezden yayılan halka
                if (swA > 0) {
                    const pp = (t * 0.32) % 1;
                    g.beginPath(); g.arc(cx0, cy0, Rp * pp, 0, 6.2832); g.lineWidth = 1;
                    g.strokeStyle = 'rgba(' + ACC_RGB + ',' + ((1 - pp) * 0.35 * swA).toFixed(3) + ')'; g.stroke();
                }
                // gerçek canlı uçaklar: tarama ışını geçince parlayan noktalar
                if (t > 2.2) {
                    const bk = cl((t - 2.2) / 1.2);
                    for (const id in AC) {
                        const q = AC[id], pt = map.project([q.clng, q.clat]), dx = pt.x - cx0, dy = pt.y - cy0;
                        if (dx * dx + dy * dy > Rp * Rp * 0.94) continue;
                        const bb = (deg(Math.atan2(dx, -dy)) + 360) % 360, df = (ang - bb + 360) % 360;
                        const fd = df < 150 ? Math.pow(1 - df / 150, 1.5) : 0;
                        g.beginPath(); g.arc(pt.x, pt.y, 1.7, 0, 6.2832);
                        g.fillStyle = 'rgba(' + ACC_RGB + ',' + (bk * (0.12 + 0.8 * fd)).toFixed(3) + ')'; g.fill();
                    }
                }
                // köşe çerçeveleri ve başlık bilgileri
                const ha = cl((t - 0.2) / 0.8);
                if (ha > 0) {
                    const m = 18, L = 28;
                    g.strokeStyle = 'rgba(223,177,91,' + (0.55 * ha).toFixed(2) + ')'; g.lineWidth = 1.5; g.beginPath();
                    [[m, m, 1, 1], [w - m, m, -1, 1], [m, h - m, 1, -1], [w - m, h - m, -1, -1]].forEach(c => {
                        g.moveTo(c[0] + c[2] * L, c[1]); g.lineTo(c[0], c[1]); g.lineTo(c[0], c[1] + c[3] * L);
                    });
                    g.stroke();
                    g.font = '700 10px JetBrains Mono, monospace'; g.textBaseline = 'alphabetic';
                    g.textAlign = 'left'; g.fillStyle = 'rgba(223,177,91,' + (0.85 * ha).toFixed(2) + ')'; g.fillText('GÖKSEL // v3.0', 34, 40);
                    g.fillStyle = 'rgba(139,148,158,' + ha.toFixed(2) + ')'; g.fillText('SİVİL HAVA SAHASI RADARI', 34, 54);
                    const nd = new Date();
                    g.textAlign = 'right'; g.fillStyle = 'rgba(223,177,91,' + (0.85 * ha).toFixed(2) + ')'; g.fillText('UTC ' + nd.toISOString().substr(11, 8), w - 34, 40);
                    g.fillStyle = 'rgba(' + ACC_RGB + ',' + ha.toFixed(2) + ')'; g.fillText('TSİ ' + new Date(nd.getTime() + 3 * 3600000).toISOString().substr(11, 8), w - 34, 54);
                }
                // açılış günlüğü (geniş ekranlarda)
                if (w >= 1100) {
                    g.font = '600 10.5px JetBrains Mono, monospace'; g.textAlign = 'left';
                    BOOT.forEach((b, i) => {
                        if (t < b[0]) return;
                        const n = Object.keys(AC).length;
                        const txt = b[1] === '#N' ? (n ? n + ' HAVA ARACI TESPİT EDİLDİ' : 'CANLI VERİ BEKLENİYOR…') : b[1];
                        const typed = (t - b[0]) * 42;
                        g.fillStyle = i === BOOT.length - 1 ? 'rgba(0,230,118,0.95)' : 'rgba(' + ACC_RGB + ',0.8)';
                        g.fillText('> ' + txt.substr(0, Math.floor(typed)) + (typed < txt.length && Math.floor(now / 250) % 2 ? '▌' : ''), 26, h - 30 - (BOOT.length - 1 - i) * 16);
                    });
                }

                if (!welcomed && t >= T_WELCOME) { welcomed = true; $('intro-welcome').classList.add('show'); }
                $('intro-bar').style.width = (cl(t / T_END) * 100).toFixed(1) + '%';
                if (!done && t >= T_END) finish(false);
            }

            function reveal(s) {
                document.querySelectorAll(s[0]).forEach(el => {
                    el.classList.remove('rv-wait'); el.classList.add('rv-in');
                    setTimeout(() => el.classList.remove('rv-in'), s[1] || 1500);
                });
            }
            function finish(fast) {
                if (done) return; done = true;
                document.body.classList.remove('intro-run');
                document.removeEventListener('keydown', onKey, true);
                root.classList.add('out');
                if (fast) { root.style.transitionDuration = '.45s'; map.stop(); map.easeTo({ zoom: 4.8, duration: 700 }); }
                setTimeout(() => { cancelAnimationFrame(raf); window.removeEventListener('resize', size); root.remove(); }, fast ? 600 : 1300);
                const start = fast ? 100 : 600, gap = fast ? 110 : 600;
                SEQ.forEach((s, i) => setTimeout(() => reveal(s), start + i * gap));
            }
            function onKey(e) {
                e.stopPropagation();
                if (e.key === 'Escape' || e.key === ' ' || e.key === 'Enter') { e.preventDefault(); finish(true); }
            }
            document.addEventListener('keydown', onKey, true);
            root.addEventListener('click', () => finish(true));
            requestAnimationFrame(frame);
        }

        // ---------- AÇILIŞ ----------
        const saved = load();
        applySettings();
        if (saved && saved.zones) {
            saved.zones.forEach(s => zoneEkle(s.lat, s.lng, s.name, { id: s.id, radius: s.radius, paused: s.paused, silent: true }));
            zoneSeq = zones.length;
            if (saved.activeId && zones.some(z => z.id === saved.activeId)) setActive(saved.activeId);
            if (zones.length) setTicker('Kayıtlı ' + zones.length + ' gözlem alanı geri yüklendi.', 6000);
        }
        try { NOTES = JSON.parse(localStorage.getItem('goksel.notes') || '[]'); } catch (e) { NOTES = []; }
        $('city-chips').innerHTML = CITIES.map((c, i) => '<button class="mini-action-btn" data-act="goCity" data-i="' + i + '">' + c[0] + '</button>').join('');
        renderZones(); renderNotes(); renderWx(activeZone()); applySettings(); updateStats();
        setInterval(() => fetchWeather(activeZone()), 600000);
        setTimeout(radarTaramasi, 800);
        introBaslat();
    })();
    </script>
</body>
</html>
"""


def fetch_flights():
    """OpenSky'dan veriyi çeker ve istemcinin kullanacağı biçime dönüştürür."""
    url = (f"https://opensky-network.org/api/states/all"
           f"?lamin={LAMIN}&lomin={LOMIN}&lamax={LAMAX}&lomax={LOMAX}&extended=1")
    headers = get_opensky_headers()

    try:
        response = requests.get(url, headers=headers, timeout=12)
    except Exception:
        return {"ok": False, "auth_mode": "BAĞLANTI HATASI", "flights": []}

    remaining = response.headers.get("X-Rate-Limit-Remaining")

    if response.status_code == 429:
        retry = response.headers.get("X-Rate-Limit-Retry-After-Seconds")
        CACHE["backoff_until"] = time.time() + (int(retry) if retry and retry.isdigit() else 60)
        return {"ok": False, "auth_mode": "LİMİT AŞILDI (429)", "flights": [], "remaining": remaining}

    if response.status_code != 200:
        return {"ok": False, "auth_mode": f"API HATA ({response.status_code})", "flights": [], "remaining": remaining}

    data = response.json()
    states = data.get("states") or []
    now = int(time.time())
    data_age = max(0, now - int(data.get("time") or now))
    flights = []

    for s in states:
        if s[5] is None or s[6] is None:
            continue

        alt_m = s[7] if s[7] is not None else (s[13] if len(s) > 13 and s[13] is not None else 0.0)
        vel_ms = float(s[9]) if s[9] is not None else 0.0
        vr_ms = float(s[11]) if len(s) > 11 and s[11] is not None else 0.0

        flights.append({
            "icao24": str(s[0]),
            "callsign": str(s[1]).strip() if s[1] and str(s[1]).strip() else "N/A",
            "country": str(s[2]) if s[2] else "BİLİNMİYOR",
            "lat": float(s[6]),
            "lng": float(s[5]),
            "heading": int(s[10]) if s[10] is not None else 0,
            "altitude": int(float(alt_m) * 3.28084),
            "velocity": int(vel_ms * 1.94384),
            "vrate": int(vr_ms * 196.85),            # ft/dk
            "ground": bool(s[8]),
            "squawk": str(s[14]) if len(s) > 14 and s[14] else "",
            "cat": int(s[17]) if len(s) > 17 and s[17] is not None else 0,
        })

    return {"ok": True, "auth_mode": TOKEN_CACHE["mode"], "flights": flights,
            "data_age": data_age, "remaining": remaining}


# ---------- UÇAK BİLGİSİ (model, tescil, işletmeci, rota) ----------
# Veri önce hexdb.io, bulunamazsa OpenSky metadata servisinden alınır ve bellekte önbelleğe yazılır.
INFO_CACHE = {}
ROUTE_CACHE = {}
INFO_TTL = 24 * 3600
NEG_TTL = 600
HEX_RE = re.compile(r"^[0-9a-f]{6}$")
CS_RE = re.compile(r"^[A-Z0-9]{2,8}$")
HTTP_HEADERS = {"User-Agent": "goksel-radar/3.0 (+https://github.com/fur24kan41-ctrl/goksel-radar)"}


def _cache_get(store, key):
    item = store.get(key)
    if item and time.time() < item[0]:
        return item[1]
    return None


def _cache_put(store, key, value, ttl):
    if len(store) > 5000:
        store.clear()
    store[key] = (time.time() + ttl, value)


def _txt(v):
    return str(v).strip() if v is not None else ""


def lookup_aircraft(icao24):
    info = {"found": False, "icao24": icao24, "registration": "", "manufacturer": "",
            "model": "", "typecode": "", "operator": ""}
    try:
        r = requests.get(f"https://hexdb.io/api/v1/aircraft/{icao24}", headers=HTTP_HEADERS, timeout=6)
        if r.status_code == 200:
            j = r.json()
            if isinstance(j, dict):
                info.update(registration=_txt(j.get("Registration")), manufacturer=_txt(j.get("Manufacturer")),
                            model=_txt(j.get("Type")), typecode=_txt(j.get("ICAOTypeCode")),
                            operator=_txt(j.get("RegisteredOwners")))
    except Exception:
        pass
    if not (info["typecode"] or info["model"]):
        try:
            r = requests.get(f"https://opensky-network.org/api/metadata/aircraft/icao/{icao24}",
                             headers=HTTP_HEADERS, timeout=6)
            if r.status_code == 200:
                j = r.json()
                if isinstance(j, dict):
                    info.update(registration=info["registration"] or _txt(j.get("registration")),
                                manufacturer=_txt(j.get("manufacturerName")), model=_txt(j.get("model")),
                                typecode=_txt(j.get("typecode")),
                                operator=info["operator"] or _txt(j.get("operator")) or _txt(j.get("owner")))
        except Exception:
            pass
    info["found"] = bool(info["typecode"] or info["model"] or info["registration"])
    return info


def lookup_route(callsign):
    try:
        r = requests.get(f"https://hexdb.io/api/v1/route/icao/{callsign}", headers=HTTP_HEADERS, timeout=6)
        if r.status_code == 200:
            j = r.json()
            parts = [p for p in _txt(j.get("route") if isinstance(j, dict) else "").split("-") if p]
            if len(parts) >= 2:
                return {"from": parts[0], "to": parts[-1]}
    except Exception:
        pass
    return None


@app.route('/api/aircraft/<icao24>')
def api_aircraft(icao24):
    icao24 = icao24.lower()
    if not HEX_RE.match(icao24):
        return jsonify({"found": False, "error": "gecersiz icao24"}), 400

    info = _cache_get(INFO_CACHE, icao24)
    if info is None:
        info = lookup_aircraft(icao24)
        _cache_put(INFO_CACHE, icao24, info, INFO_TTL if info["found"] else NEG_TTL)

    out = dict(info)
    out["route"] = None
    cs = (request.args.get("cs") or "").strip().upper()
    if CS_RE.match(cs):
        route = _cache_get(ROUTE_CACHE, cs)
        if route is None:
            route = lookup_route(cs) or {}
            _cache_put(ROUTE_CACHE, cs, route, 1800 if route else 600)
        out["route"] = route or None
    return jsonify(out)


@app.route('/')
def index():
    return Response(RADAR_HTML, mimetype='text/html')


@app.route('/api/flights')
def get_flights():
    with CACHE_LOCK:
        now = time.time()
        cached = CACHE["payload"]

        # Taze önbellek varsa OpenSky'a gitme
        if cached and now - CACHE["ts"] < CACHE_TTL:
            out = dict(cached)
            out["age"] = round(now - CACHE["ts"], 1)
            return jsonify(out)

        # Limit aşıldıysa bekleme süresi dolana kadar eski veriyi ver
        if now < CACHE["backoff_until"]:
            out = dict(cached) if cached else {"flights": []}
            out.update({"ok": False, "stale": bool(cached), "auth_mode": "LİMİT BEKLEME",
                        "age": round(now - CACHE["ts"], 1) if cached else 0})
            return jsonify(out)

        payload = fetch_flights()
        if payload["ok"]:
            CACHE["payload"], CACHE["ts"] = payload, time.time()
            out = dict(payload)
            out["age"] = 0
            return jsonify(out)

        # Hata: varsa son bilinen veriyi "bayat" olarak döndür
        if cached:
            out = dict(cached)
            out.update({"ok": False, "stale": True, "auth_mode": payload["auth_mode"],
                        "remaining": payload.get("remaining"), "age": round(now - CACHE["ts"], 1)})
            return jsonify(out)
        return jsonify(payload)


if __name__ == '__main__':
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port, debug=False, threaded=True)
