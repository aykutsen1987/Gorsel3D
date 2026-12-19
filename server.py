# Gorsel3D aracı sunucu (Render ücretsiz plan için). Yalnızca Python standart kütüphanesi.
#
# Kaggle -> POST /colab/ac     {anahtar, adres, sifre, konu, oturum}   (açılışta ve her ~60 sn'de bir "ben buradayım")
# Kaggle -> POST /colab/kapat  {anahtar}
# PC/App -> POST /pc/bak       {anahtar}  ->  {durum: yok|acik|kapali, adres, olay, uyanma}   (servis şifresi PC'lere verilmez)
# PC/App -> POST /pc/onay      {anahtar, istemci, hash}   (hash = PC'nin kendi gizli anahtarının SHA-256'sı)
# PC/App -> POST /pc/uyandir   {anahtar}  -> saat 12:00-21:00 (TR) ise kapalı Kaggle not defterini Kaggle API ile başlatır
# Kaggle -> POST /colab/istemciler {anahtar} -> {hashler: [...]}   (servis yalnızca onaylı PC'leri kabul eder)
#
# (/colab/* yolları eski adıyla kaldı; Kaggle hücresi bunları kullanıyor, değiştirme.)
# Uyandırma için Render ortam değişkenleri: KAGGLE_USERNAME, KAGGLE_KEY  (isteğe bağlı: KAGGLE_KERNEL, KAGGLE_DATASET)
#
# Eşleştirme anahtarını uygulama üretir; sunucu yalnızca SHA-256 özetini saklar. Kayıtlar bellekte tutulur
# (Render yeniden başlarsa Kaggle bir sonraki "buradayım" çağrısında kaydı kendisi yeniler).
import base64, hashlib, json, os, re, threading, time, urllib.error, urllib.parse, urllib.request
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CANLI = 150            # sn: bu süredir "buradayım" gelmediyse servis kapalı sayılır
SAKLA = 24 * 3600      # sn: bu süreden eski kayıtlar silinir
MAKS_KAYIT = 2000
MAKS_GOVDE = 4096
DAKIKA_LIMIT = 90      # IP başına dakikada en fazla istek

KAYIT, ISTEMCI, LIM, L = {}, {}, defaultdict(deque), threading.Lock()   # ISTEMCI: anahtar -> {istemci_id: sifre_ozeti}
OZET = re.compile(r"[0-9a-f]{64}")
MAKS_ISTEMCI = 500
ANAHTAR = re.compile(r"[A-Za-z0-9_-]{16,64}")
KISA = re.compile(r"[A-Za-z0-9_-]{0,80}")

# ---- çalışma saatleri ve Kaggle uyandırma ----
ACILIS, KAPANIS = 12, 21          # Türkiye saati (UTC+3): yalnızca bu aralıkta GPU başlatılır
UYANMA_BEKLE = 10 * 60            # sn: uyandırma isteğinden sonra yenisini göndermeden önce beklenecek süre
KAPALI_MESAJ = f"Sistem şu an kapalıdır ({ACILIS:02d}:00 - {KAPANIS:02d}:00 arası aktiftir)"
KAGGLE_USER = os.environ.get("KAGGLE_USERNAME", "").strip()
KAGGLE_KEY = os.environ.get("KAGGLE_KEY", "").strip()                    # kaggle.json içindeki "key"
KAGGLE_TOKEN = os.environ.get("KAGGLE_API_TOKEN", "").strip()            # yeni tip erişim jetonu (varsa key yerine kullanılır)
KAGGLE_DATASET = os.environ.get("KAGGLE_DATASET", "aykutsen1987/gorsel3d-modeller").strip()
KAGGLE_KERNEL = os.environ.get("KAGGLE_KERNEL", "").strip() or (KAGGLE_USER + "/gorsel3d-servis")     # kullanici/not-defteri-adi
NOTEBOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kaggle_notebook.ipynb")
UYAN = {"ts": 0.0, "hata": "", "calisiyor": False}


def notebook_var():
    return os.path.exists(NOTEBOOK)


def tr_simdi():
    return datetime.now(timezone.utc) + timedelta(hours=3)


def calisma_saati():
    return ACILIS <= tr_simdi().hour < KAPANIS


def kaggle_istek(yol, veri=None, zaman=60):
    h = {"Content-Type": "application/json", "User-Agent": "Gorsel3D-uyandir"}
    if KAGGLE_TOKEN: h["Authorization"] = "Bearer " + KAGGLE_TOKEN
    else: h["Authorization"] = "Basic " + base64.b64encode(f"{KAGGLE_USER}:{KAGGLE_KEY}".encode()).decode()
    body = json.dumps(veri).encode() if veri is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request("https://www.kaggle.com/api/v1" + yol, data=body, headers=h), timeout=zaman) as r:
            return json.loads(r.read().decode("utf-8", "ignore") or "{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Kaggle {e.code}: " + e.read()[:300].decode("utf-8", "ignore"))


def kaggle_durum():
    """not defterinin son çalışma durumu: 'queued' | 'running' | 'complete' | 'error' ... (alınamazsa None)"""
    try:
        sahip, _, ad = KAGGLE_KERNEL.partition("/")
        d = kaggle_istek("/kernels/status?" + urllib.parse.urlencode({"userName": sahip, "kernelSlug": ad}), zaman=30)
        return str(d.get("status", "")).lower().replace("kernelworkerstatus.", "") or None
    except Exception:
        return None


def kaggle_baslat():
    """kaggle kernels push ile aynı: not defterini GPU açık ve model veri seti bağlı olarak yeni sürüm olarak kaydedip çalıştırır"""
    with open(NOTEBOOK, encoding="utf-8") as f: metin = f.read()
    ad = KAGGLE_KERNEL.partition("/")[2]
    d = kaggle_istek("/kernels/push", {
        "slug": KAGGLE_KERNEL, "newTitle": ad, "text": metin, "language": "python", "kernelType": "notebook",
        "isPrivate": True, "enableGpu": True, "enableInternet": True, "datasetDataSources": [KAGGLE_DATASET],
        "competitionDataSources": [], "kernelDataSources": [], "modelDataSources": [], "categoryIds": []})
    if d.get("error"): raise RuntimeError("Kaggle: " + str(d["error"])[:300])


def uyandir_is(k):
    try:
        bitis = time.time() + 240
        while True:
            d = kaggle_durum()
            if d not in ("queued", "running"): break
            with L: v = KAYIT.get(k)
            az_once_kapandi = bool(v and v["kapali"] and time.time() - v["ts"] < 600)
            if not az_once_kapandi: return            # zaten açılıyor/çalışıyor: ikinci kez başlatma
            if time.time() > bitis: break
            time.sleep(10)                            # kapanış tamamlanana kadar bekle, sonra yeniden başlat
        kaggle_baslat()
    except Exception as e:
        with L: UYAN.update(hata=str(e)[:300], ts=0.0)
    finally:
        with L: UYAN["calisiyor"] = False


def kimlik(anahtar):
    return hashlib.sha256(anahtar.encode()).hexdigest()


def temizle(simdi):
    for k in [k for k, v in KAYIT.items() if simdi - v["ts"] > SAKLA]:
        del KAYIT[k]; ISTEMCI.pop(k, None)
    while len(KAYIT) > MAKS_KAYIT:
        del KAYIT[min(KAYIT, key=lambda k: KAYIT[k]["ts"])]


class Hata(Exception):
    def __init__(s, kod, mesaj): super().__init__(mesaj); s.kod = kod


def isle(yol, g):
    anahtar = str(g.get("anahtar", ""))
    if not ANAHTAR.fullmatch(anahtar): raise Hata(400, "Geçersiz anahtar")
    k, simdi = kimlik(anahtar), time.time()
    with L:
        temizle(simdi)
        if yol == "/colab/ac":
            adres, sifre = str(g.get("adres", "")).rstrip("/"), str(g.get("sifre", ""))
            konu, oturum = str(g.get("konu", "")), str(g.get("oturum", ""))
            if not (adres.startswith("https://") and len(adres) <= 300): raise Hata(400, "Geçersiz adres")
            if not (KISA.fullmatch(sifre) and KISA.fullmatch(konu) and KISA.fullmatch(oturum)): raise Hata(400, "Geçersiz alan")   # şifre artık saklanmaz/iletilmez; yalnızca eski not defteri göndersin diye kabul edilir
            sifre = ""
            eski = KAYIT.get(k)
            oturum = oturum or "o"
            yeni_oturum = not eski or eski["oturum"] != oturum or eski["kapali"]
            if yeni_oturum: ISTEMCI.pop(k, None)      # servis yeniden açıldı: önceki onaylar geçersiz, herkes yeniden onaylar
            UYAN["ts"] = 0.0                          # servis ayağa kalktı: bekleme süresi biter (kapanınca yeniden uyandırılabilir)
            KAYIT[k] = {"adres": adres, "sifre": sifre, "konu": konu, "oturum": oturum, "ts": simdi, "kapali": False,
                        "olay": oturum + (":" + str(int(simdi)) if yeni_oturum and eski and eski["oturum"] == oturum else "")}
            return {"ok": True}
        if yol == "/colab/kapat":
            if k in KAYIT: KAYIT[k].update(kapali=True, ts=simdi)
            UYAN["ts"] = 0.0
            return {"ok": True}
        if yol == "/pc/bak":
            v = KAYIT.get(k)
            uy = {"calisiyor": UYAN["calisiyor"], "hata": UYAN["hata"]}
            if not v: return {"durum": "yok", "uyanma": uy}
            if v["kapali"] or simdi - v["ts"] > CANLI: return {"durum": "kapali", "olay": v["olay"], "uyanma": uy}
            return {"durum": "acik", "adres": v["adres"], "olay": v["olay"], "uyanma": uy}      # şifre/konu PC'lere verilmez
        if yol == "/pc/uyandir":
            if not calisma_saati(): raise Hata(403, KAPALI_MESAJ)
            v = KAYIT.get(k)
            if v and not v["kapali"] and simdi - v["ts"] <= CANLI: return {"durum": "acik"}
            if UYAN["calisiyor"] or simdi - UYAN["ts"] < UYANMA_BEKLE: return {"durum": "uyaniyor"}
            if not ((KAGGLE_USER and KAGGLE_KEY) or KAGGLE_TOKEN): raise Hata(424, "Uyandırma ayarlı değil: Render'da KAGGLE_USERNAME / KAGGLE_KEY eksik")      # 5xx değil: PC "sunucuya ulaşılamadı" sanmasın
            if not notebook_var(): raise Hata(424, "Uyandırma ayarlı değil: kaggle_notebook.ipynb dosyası GitHub'daki sunucu klasöründe (server.py ile aynı yerde) yok")
            UYAN.update(ts=simdi, hata="", calisiyor=True)
            threading.Thread(target=uyandir_is, args=(k,), daemon=True).start()
            return {"durum": "uyaniyor"}
        if yol == "/pc/onay":
            v = KAYIT.get(k)
            ist, ozet = str(g.get("istemci", "")), str(g.get("hash", ""))
            if not v or v["kapali"] or simdi - v["ts"] > CANLI: raise Hata(409, "Sistem açık değil")
            if not (ANAHTAR.fullmatch(ist) and OZET.fullmatch(ozet)): raise Hata(400, "Geçersiz istemci")
            d = ISTEMCI.setdefault(k, {})
            if ist not in d and len(d) >= MAKS_ISTEMCI: raise Hata(429, "Çok fazla istemci")
            d[ist] = ozet
            return {"ok": True}
        if yol == "/colab/istemciler":
            return {"hashler": sorted(set(ISTEMCI.get(k, {}).values()))}
    raise Hata(404, "Yok")


class Istek(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Gorsel3D"

    def log_message(s, *a): pass

    def ip(s):
        return (s.headers.get("X-Forwarded-For") or s.client_address[0]).split(",")[0].strip()

    def yanit(s, kod, govde):
        b = json.dumps(govde, ensure_ascii=False).encode() if not isinstance(govde, bytes) else govde
        s.send_response(kod); s.send_header("Content-Type", "application/json; charset=utf-8")
        s.send_header("Content-Length", str(len(b))); s.send_header("Cache-Control", "no-store"); s.end_headers(); s.wfile.write(b)

    def do_GET(s):
        if s.path in ("/", "/saglik"): return s.yanit(200, b'{"ok":true,"app":"Gorsel3D"}')
        s.yanit(404, {"hata": "Yok"})

    def do_HEAD(s): s.do_GET()

    def do_POST(s):
        try:
            simdi = time.time()
            with L:
                q = LIM[s.ip()]
                while q and simdi - q[0] > 60: q.popleft()
                if len(q) >= DAKIKA_LIMIT: raise Hata(429, "Çok fazla istek")
                q.append(simdi)
                if len(LIM) > 5000: LIM.clear()
            n = int(s.headers.get("Content-Length") or 0)
            if n > MAKS_GOVDE: raise Hata(413, "Çok büyük")
            try: g = json.loads(s.rfile.read(n) or b"{}")
            except ValueError: raise Hata(400, "Geçersiz JSON")
            if not isinstance(g, dict): raise Hata(400, "Geçersiz JSON")
            s.yanit(200, isle(s.path, g))
        except Hata as e: s.yanit(e.kod, {"hata": str(e)})
        except Exception: s.yanit(500, {"hata": "Sunucu hatası"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", port), Istek).serve_forever()
