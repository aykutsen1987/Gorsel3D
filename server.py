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
# GET /app/  -> Android uygulaması (PWA, sunucu/app klasörü). Chrome > ⋮ > "Ana ekrana ekle" ile uygulama gibi kurulur.
#
# Eşleştirme anahtarını uygulama üretir; sunucu yalnızca SHA-256 özetini saklar. Kayıtlar bellekte tutulur
# (Render yeniden başlarsa Kaggle bir sonraki "buradayım" çağrısında kaydı kendisi yeniler).
import hmac, base64, hashlib, json, os, re, threading, time, urllib.error, urllib.parse, urllib.request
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
# ---- VoxeraMeta: ikinci Kaggle not defteri (aynı anda yalnızca biri çalışır, GPU ortak) ----
KAGGLE_KERNEL_V = os.environ.get("VOXERA_KERNEL", "").strip() or (KAGGLE_USER + "/voxerameta-servis")
KAGGLE_DATASET_V = [x.strip() for x in os.environ.get("VOXERA_DATASET", "").split(",") if x.strip()]   # virgülle birden çok parça          # model veri seti (yoksa modeller internetten iner, daha yavaş)
NOTEBOOK_V = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kaggle_voxera.ipynb")
VOXERA_URL = os.environ.get("VOXERA_RENDER_URL", "https://voxerameta-ai-backend.onrender.com").strip().rstrip("/")
VOXERA_SECRET = os.environ.get("VOXERA_COLAB_SECRET", "").strip()        # VoxeraMeta Render'daki COLAB_SECRET ile aynı; yalnızca Kaggle'a (özel not defterine) gider
KAPI_SECRET = os.environ.get("KAPI_SECRET", "").strip()                  # VoxeraMeta Render'ın bu sunucuyu çağırırken kullandığı ortak şifre
UYAN_V = {"ts": 0.0, "hata": "", "calisiyor": False}
# ---- günlük hak (cihaz başına, Türkiye saatiyle gün): PC 4 ve Android 4; iki servis (Görsel3D / VoxeraMeta) aynı havuzu kullanır ----
HAK_PC = int(os.environ.get("GUNLUK_HAK_PC", "4"))
HAK_ANDROID = int(os.environ.get("GUNLUK_HAK_ANDROID", "4"))
HAK_DOSYA = os.environ.get("HAK_DOSYA", "/tmp/gorsel3d_hak.json")      # Render yeniden başlarsa (uyku hariç) sayaç kaybolmasın
HAK = {}                                                                # "gün|istemci" -> kullanılan
SERVISLER = ("gorsel3d", "voxerameta")
APP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app")      # Android uygulaması (PWA) dosyaları: /app/ adresinden sunulur
TUR = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".json": "application/json", ".webmanifest": "application/manifest+json",
       ".png": "image/png", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".css": "text/css; charset=utf-8"}


def notebook_var():
    return os.path.exists(NOTEBOOK)


def tr_simdi():
    return datetime.now(timezone.utc) + timedelta(hours=3)


def hak_yukle():
    try:
        with open(HAK_DOSYA, encoding="utf-8") as f: HAK.update(json.load(f))
    except Exception: pass


def hak_yaz():
    try:
        with open(HAK_DOSYA, "w", encoding="utf-8") as f: json.dump(HAK, f)
    except Exception: pass


def hak_durumu(ist, degistir=0):
    """Çağıran L kilidini tutmalı. degistir: +1 hak al, -1 iade. Döner: {limit, kullanilan, kalan}"""
    gun = tr_simdi().strftime("%Y-%m-%d")
    for k in [k for k in HAK if not k.startswith(gun)]: del HAK[k]      # eski günler silinir
    limit = HAK_ANDROID if ist.startswith("and-") else HAK_PC
    a = gun + "|" + ist
    k = HAK.get(a, 0)
    if degistir > 0:
        if k >= limit: raise Hata(429, f"Günlük hakkın doldu: bugün {limit}/{limit} kullandın. Haklar her gece 00:00'da (Türkiye saati) yenilenir", {"dialog": "hak", "limit": limit, "kullanilan": k, "kalan": 0})
        k += 1; HAK[a] = k; hak_yaz()
    elif degistir < 0 and k > 0:
        k -= 1; HAK[a] = k; hak_yaz()
    return {"limit": limit, "kullanilan": k, "kalan": max(0, limit - k)}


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


def kaggle_durum(kernel=None):
    """not defterinin son çalışma durumu: 'queued' | 'running' | 'complete' | 'error' ... (alınamazsa None)"""
    try:
        sahip, _, ad = (kernel or KAGGLE_KERNEL).partition("/")
        d = kaggle_istek("/kernels/status?" + urllib.parse.urlencode({"userName": sahip, "kernelSlug": ad}), zaman=30)
        return str(d.get("status", "")).lower().replace("kernelworkerstatus.", "") or None
    except Exception:
        return None


def kaggle_baslat(servis="gorsel3d"):
    """kaggle kernels push ile aynı: not defterini GPU açık ve model veri seti bağlı olarak yeni sürüm olarak kaydedip çalıştırır"""
    v = servis == "voxerameta"
    with open(NOTEBOOK_V if v else NOTEBOOK, encoding="utf-8") as f: metin = f.read()
    if v:                       # gizli değerler GitHub'daki dosyada değil, yalnızca Kaggle'a giden kopyada bulunur (not defteri özel)
        metin = metin.replace("__RENDER_URL__", VOXERA_URL).replace("__COLAB_SECRET__", VOXERA_SECRET)
    kernel = KAGGLE_KERNEL_V if v else KAGGLE_KERNEL
    ad = kernel.partition("/")[2]
    veri = KAGGLE_DATASET_V if v else [KAGGLE_DATASET]
    d = kaggle_istek("/kernels/push", {
        "slug": kernel, "newTitle": ad, "text": metin, "language": "python", "kernelType": "notebook",
        "isPrivate": True, "enableGpu": True, "enableInternet": True, "datasetDataSources": veri,
        "competitionDataSources": [], "kernelDataSources": [], "modelDataSources": [], "categoryIds": []})
    if d.get("error"): raise RuntimeError("Kaggle: " + str(d["error"])[:300])


def baska_servis_mesgul(servis):
    """GPU tek: öbür servisin not defteri sırada/çalışıyorsa bu servis başlatılmaz"""
    d = kaggle_durum(KAGGLE_KERNEL if servis == "voxerameta" else KAGGLE_KERNEL_V)
    return d in ("queued", "running")


MESGUL_MESAJ = {"gorsel3d": "Sistem şu an VoxeraMeta için kullanılıyor. Birkaç dakika sonra tekrar dene",
                "voxerameta": "Sistem şu an Görsel3D için kullanılıyor. Birkaç dakika sonra tekrar dene"}


def uyandir_is(k):
    try:
        if baska_servis_mesgul("gorsel3d"): raise RuntimeError(MESGUL_MESAJ["gorsel3d"])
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


def uyandir_voxera():
    try:
        d = kaggle_durum(KAGGLE_KERNEL_V)
        if d in ("queued", "running"): return              # zaten açılıyor/çalışıyor
        kaggle_baslat("voxerameta")
    except Exception as e:
        with L: UYAN_V.update(hata=str(e)[:300], ts=0.0)
    finally:
        with L: UYAN_V["calisiyor"] = False


def kapi(yol, g, gizli):
    """VoxeraMeta'nın Render sunucusu için kapı: çalışma saati + günlük hak + tek GPU kuralı + Kaggle uyandırma"""
    if not KAPI_SECRET: raise Hata(424, "Kapı ayarlı değil: Render'da KAPI_SECRET eksik")
    if not hmac.compare_digest(hashlib.sha256(gizli.encode()).digest(), hashlib.sha256(KAPI_SECRET.encode()).digest()): raise Hata(401, "Yetkisiz")
    ist = str(g.get("istemci", ""))
    if not ANAHTAR.fullmatch(ist): raise Hata(400, "Geçersiz cihaz kimliği")
    if yol == "/kapi/durum":
        with L: return {"calisiyor": UYAN_V["calisiyor"], "hata": UYAN_V["hata"], "hak": hak_durumu(ist)}
    if yol == "/kapi/iade":
        with L: return hak_durumu(ist, -1)
    if yol != "/kapi/baslat": raise Hata(404, "Yok")
    if not calisma_saati(): raise Hata(403, KAPALI_MESAJ, {"dialog": "saat"})
    uyandir = bool(g.get("uyandir"))
    if uyandir:
        if not ((KAGGLE_USER and KAGGLE_KEY) or KAGGLE_TOKEN): raise Hata(424, "Uyandırma ayarlı değil: Render'da KAGGLE_USERNAME / KAGGLE_KEY eksik")
        if not os.path.exists(NOTEBOOK_V): raise Hata(424, "kaggle_voxera.ipynb dosyası sunucu klasöründe yok")
        if not VOXERA_SECRET: raise Hata(424, "Render'da VOXERA_COLAB_SECRET eksik")
        if baska_servis_mesgul("voxerameta"): raise Hata(409, MESGUL_MESAJ["voxerameta"], {"dialog": "mesgul"})   # hak harcanmadan reddedilir
    with L: hk = hak_durumu(ist, 1)
    if uyandir:
        with L:
            if not UYAN_V["calisiyor"] and time.time() - UYAN_V["ts"] > 180:
                UYAN_V.update(ts=time.time(), hata="", calisiyor=True)
                threading.Thread(target=uyandir_voxera, daemon=True).start()
    return {"durum": "uyaniyor" if uyandir else "acik", "hak": hk}


def kimlik(anahtar):
    return hashlib.sha256(anahtar.encode()).hexdigest()


def temizle(simdi):
    for k in [k for k, v in KAYIT.items() if simdi - v["ts"] > SAKLA]:
        del KAYIT[k]; ISTEMCI.pop(k, None)
    while len(KAYIT) > MAKS_KAYIT:
        del KAYIT[min(KAYIT, key=lambda k: KAYIT[k]["ts"])]


class Hata(Exception):
    def __init__(s, kod, mesaj, ek=None): super().__init__(mesaj); s.kod = kod; s.ek = ek or {}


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
            ist = str(g.get("istemci", ""))
            hk = hak_durumu(ist) if ANAHTAR.fullmatch(ist) else None
            if not v: return {"durum": "yok", "uyanma": uy, "hak": hk}
            if v["kapali"] or simdi - v["ts"] > CANLI: return {"durum": "kapali", "olay": v["olay"], "uyanma": uy, "hak": hk}
            return {"durum": "acik", "adres": v["adres"], "olay": v["olay"], "uyanma": uy, "hak": hk}      # şifre/konu PC'lere verilmez
        if yol == "/pc/hak":
            ist, islem, servis = str(g.get("istemci", "")), str(g.get("islem", "bak")), str(g.get("servis", "gorsel3d"))
            if not ANAHTAR.fullmatch(ist): raise Hata(400, "Geçersiz istemci")
            if servis not in SERVISLER or islem not in ("bak", "al", "iade"): raise Hata(400, "Geçersiz istek")
            if islem == "al" and not calisma_saati(): raise Hata(403, KAPALI_MESAJ, {"dialog": "saat"})
            return hak_durumu(ist, {"bak": 0, "al": 1, "iade": -1}[islem])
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
        s.send_header("Content-Length", str(len(b))); s.send_header("Cache-Control", "no-store"); s.cors(); s.end_headers(); s.wfile.write(b)

    def cors(s):          # Android uygulaması (tarayıcı tabanlı) Render'a bu adresten istek atar; yetki zaten gizli anahtarla sağlanır
        s.send_header("Access-Control-Allow-Origin", "*"); s.send_header("Access-Control-Allow-Headers", "Content-Type")
        s.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS"); s.send_header("Access-Control-Max-Age", "86400")

    def do_OPTIONS(s):
        s.send_response(204); s.cors(); s.send_header("Content-Length", "0"); s.end_headers()

    def statik(s):
        """/app/...  ->  sunucu/app/ klasöründeki Android uygulaması dosyaları (PWA)"""
        yol = urllib.parse.unquote(s.path.split("?")[0])
        ad = "index.html" if yol in ("/app", "/app/") else yol[len("/app/"):]
        dosya = os.path.realpath(os.path.join(APP_DIR, ad))
        if not dosya.startswith(APP_DIR + os.sep) or not os.path.isfile(dosya): return s.yanit(404, {"hata": "Yok"})
        uz = os.path.splitext(dosya)[1].lower()
        with open(dosya, "rb") as f: b = f.read()
        s.send_response(200); s.send_header("Content-Type", TUR.get(uz, "application/octet-stream")); s.send_header("Content-Length", str(len(b)))
        s.send_header("Cache-Control", "no-cache" if uz in (".html", ".js", ".json", ".webmanifest") else "public, max-age=86400")
        if ad == "sw.js": s.send_header("Service-Worker-Allowed", "/app/")
        s.cors(); s.end_headers(); s.wfile.write(b)

    def do_GET(s):
        if s.path in ("/", "/saglik"): return s.yanit(200, b'{"ok":true,"app":"Gorsel3D"}')
        if s.path == "/app": s.send_response(301); s.send_header("Location", "/app/"); s.send_header("Content-Length", "0"); s.end_headers(); return
        if s.path.startswith("/app/"): return s.statik()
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
            if s.path.startswith("/kapi/"): s.yanit(200, kapi(s.path, g, s.headers.get("X-Kapi-Secret", "")))
            else: s.yanit(200, isle(s.path, g))
        except Hata as e: s.yanit(e.kod, {"hata": str(e), **e.ek})
        except Exception: s.yanit(500, {"hata": "Sunucu hatası"})


hak_yukle()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", port), Istek).serve_forever()
