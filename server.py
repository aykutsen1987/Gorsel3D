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
# GET /yonetim  -> yönetim sayfası (şifre: Render ortam değişkeni ADMIN_SIFRE, en az 12 karakter); yalnızca okuma.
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
# ---- StyleMeta (aynı Kaggle hesabı, üçüncü not defteri) ----
KAGGLE_KERNEL_S = os.environ.get("STYLEMETA_KERNEL", "").strip() or (KAGGLE_USER + "/stylemeta-servis")
NOTEBOOK_S = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kaggle_stylemeta.ipynb")
STYLEMETA_URL = os.environ.get("STYLEMETA_RENDER_URL", "").strip().rstrip("/")
KAGGLE_DATASET_S = os.environ.get("STYLEMETA_DATASET", "").strip() or "aykutsen1987/stylemeta-weights"   # model veri seti
UYAN_S, L_S = {"ts": 0.0}, threading.Lock()
VOXERA_URL = os.environ.get("VOXERA_RENDER_URL", "https://voxerameta-ai-backend.onrender.com").strip().rstrip("/")
VOXERA_SECRET = os.environ.get("VOXERA_COLAB_SECRET", "").strip()        # VoxeraMeta Render'daki COLAB_SECRET ile aynı; yalnızca Kaggle'a (özel not defterine) gider
KAPI_SECRET = os.environ.get("KAPI_SECRET", "").strip()                  # VoxeraMeta Render'ın bu sunucuyu çağırırken kullandığı ortak şifre
UYAN_V = {"ts": 0.0, "hata": "", "calisiyor": False}
# ---- günlük hak (cihaz başına, Türkiye saatiyle gün): PC 4 ve Android 4; iki servis (Görsel3D / VoxeraMeta) aynı havuzu kullanır ----
HAK_PC = int(os.environ.get("GUNLUK_HAK_PC", "3"))
HAK_ANDROID = int(os.environ.get("GUNLUK_HAK_ANDROID", "3"))
HAK_DOSYA = os.environ.get("HAK_DOSYA", "/tmp/gorsel3d_hak.json")      # Render yeniden başlarsa (uyku hariç) sayaç kaybolmasın
HAK = {}                                                                # "gün|istemci" -> kullanılan
SERVISLER = ("gorsel3d", "voxerameta")
APP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app")      # Android uygulaması (PWA) dosyaları: /app/ adresinden sunulur
TUR = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".json": "application/json", ".webmanifest": "application/manifest+json",
       ".png": "image/png", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".css": "text/css; charset=utf-8"}


# ---- Yönetim sayfası (yalnızca okuma): GET /yonetim  +  POST /yonetim/veri (başlık X-Admin-Sifre) ----
ADMIN_SIFRE = os.environ.get("ADMIN_SIFRE", "").strip()                  # en az 12 karakter; boşsa yönetim sayfası kapalı
ADMIN_DOSYA = os.environ.get("ADMIN_DOSYA", "/tmp/gorsel3d_yonetim.json")
ADMIN_HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "yonetim.html")
KAGGLE_HAFTALIK_SAAT = float(os.environ.get("KAGGLE_HAFTALIK_SAAT", "30"))
KAGGLE_HAFTA_GUNU = int(os.environ.get("KAGGLE_HAFTA_GUNU", "5"))        # haftalık kotanın yenilendiği gün (UTC): 0=Pzt ... 5=Cmt (yaklaşık; Kaggle sayfasındaki sayı esastır)
LA = threading.Lock()
OLAYLAR = deque(maxlen=5000)
CIHAZ = {}                                                                # istemci -> {ilk, son, gorsel3d, voxerameta}
HAFTA = {"b": "", "gorsel3d": 0.0, "voxerameta": 0.0, "stylemeta": 0.0}                    # Kaggle GPU çalışma süresi tahmini (saniye)
KD = {s: {"d": None, "ts": 0.0} for s in ("gorsel3d", "voxerameta", "stylemeta")}      # Kaggle not defteri durumları (önbellek)
ADM = {"kirli": False, "izle_kadar": 0.0, "yoklama": 0.0, "basarisiz": defaultdict(list), "genel": []}


def olay(tur, servis="", ist="", detay=""):
    t = int(time.time())
    with LA:
        OLAYLAR.append({"t": t, "tur": tur, "s": servis, "i": ist, "d": str(detay)[:160]})
        if ist:
            c = CIHAZ.get(ist)
            if not c:
                CIHAZ[ist] = c = {"ilk": t, "son": t, "gorsel3d": 0, "voxerameta": 0}
                OLAYLAR.append({"t": t, "tur": "yeni_cihaz", "s": servis, "i": ist, "d": ""})
                if len(CIHAZ) > 3000: del CIHAZ[min(CIHAZ, key=lambda k: CIHAZ[k]["son"])]
            c["son"] = t
            if servis in ("gorsel3d", "voxerameta"):
                if tur == "hak_al": c[servis] += 1
                elif tur == "iade" and c[servis] > 0: c[servis] -= 1
        ADM["kirli"] = True


def admin_yukle():
    try:
        with open(ADMIN_DOSYA, encoding="utf-8") as f: d = json.load(f)
        OLAYLAR.extend(d.get("olaylar", [])); CIHAZ.update(d.get("cihazlar", {})); HAFTA.update(d.get("hafta", {}))
    except Exception: pass


def admin_yaz():
    with LA:
        d = {"olaylar": list(OLAYLAR), "cihazlar": CIHAZ, "hafta": HAFTA}
        ADM["kirli"] = False
        try:
            tmp = ADMIN_DOSYA + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f: json.dump(d, f)
            os.replace(tmp, ADMIN_DOSYA)
        except Exception: pass


def hafta_basi():
    """Haftalık kota penceresinin başlangıcı (UTC, KAGGLE_HAFTA_GUNU 00:00)"""
    n = datetime.now(timezone.utc)
    return (n - timedelta(days=(n.weekday() - KAGGLE_HAFTA_GUNU) % 7)).replace(hour=0, minute=0, second=0, microsecond=0)


def durum_izle(servis, simdi):
    kernel = kernel_adi(servis)
    d = kaggle_durum(kernel)
    if d is None: return
    with LA:
        k = KD[servis]; onceki, ts = k["d"], k["ts"]
        k["d"], k["ts"] = d, simdi
        b = hafta_basi().strftime("%Y-%m-%d")
        if HAFTA["b"] != b: HAFTA.update(b=b, gorsel3d=0.0, voxerameta=0.0, stylemeta=0.0)
        if d == "running" and onceki == "running" and 0 < simdi - ts < 400: HAFTA[servis] += simdi - ts; ADM["kirli"] = True
        if d in ("queued", "running"): ADM["izle_kadar"] = max(ADM["izle_kadar"], simdi + 3600)
    if d != onceki and not (onceki is None and d not in ("queued", "running")):
        olay("kaggle", servis, "", f"{onceki or '-'} → {d}")


def izleyici():
    ilk = True
    while True:
        simdi = time.time()
        try:
            if ADM["izle_kadar"] > simdi or ilk:
                if simdi - ADM["yoklama"] >= 60:
                    ADM["yoklama"] = simdi
                    for s in ("gorsel3d", "voxerameta", "stylemeta"): durum_izle(s, simdi)
            ilk = False
            if ADM["kirli"]: admin_yaz()
        except Exception: pass
        time.sleep(15)


def yoklama_tetikle():
    """yönetim sayfası açıkken durumlar 45 sn'den eskiyse arka planda yenile (isteği bekletmez)"""
    simdi = time.time()
    if simdi - ADM["yoklama"] < 45: return
    ADM["yoklama"] = simdi
    def is_():
        for s in ("gorsel3d", "voxerameta", "stylemeta"):
            try: durum_izle(s, time.time())
            except Exception: pass
    threading.Thread(target=is_, daemon=True).start()


def tr_gun(t):
    return (datetime.fromtimestamp(t, timezone.utc) + timedelta(hours=3)).strftime("%Y-%m-%d")


def tip(ist):
    return "Android" if ist.startswith("and-") else "PC"


PLATFORMLAR = [(uyg, plat, os.environ.get(env, "").strip().rstrip("/")) for uyg, plat, env in (
    ("Görsel3D", "modal", "GORSEL3D_MODAL_URL"), ("Görsel3D", "colab", "GORSEL3D_COLAB_URL"),
    ("StyleMeta", "kaggle", "STYLEMETA_KAGGLE_URL"), ("StyleMeta", "modal", "STYLEMETA_MODAL_URL"),
    ("StyleMeta", "colab", "STYLEMETA_COLAB_URL"), ("StyleMeta", "render", "STYLEMETA_RENDER_URL"),
    ("VoxeraMeta", "modal", "VOXERA_MODAL_URL"), ("VoxeraMeta", "colab", "VOXERA_COLAB_URL"))]


def platform_bak(uyg, plat, url):
    r = {"uygulama": uyg, "platform": plat, "durum": "tanimsiz", "ozet": None, "ms": 0}
    if not url:
        return r
    t = time.time()
    anahtar = os.environ.get("ADMIN_KEY", "")
    yol = "/" if plat == "colab" else "/admin/ozet"          # Colab servislerinde sayaç yok: yalnızca erişim
    try:
        q = urllib.request.Request(url + yol, headers={"X-Admin-Key": anahtar if plat != "colab" else "",
                                                       "ngrok-skip-browser-warning": "1"})
        with urllib.request.urlopen(q, timeout=25) as c:
            govde = c.read(65536)
        r["durum"] = "acik"
        if plat != "colab":
            r["ozet"] = json.loads(govde)
    except urllib.error.HTTPError as e:
        r["durum"] = "anahtar" if e.code == 401 else "acik" if plat == "colab" and e.code < 500 else "kapali"
    except Exception:
        r["durum"] = "kapali"
    r["ms"] = int((time.time() - t) * 1000)
    return r


def platform_veri():
    sonuc = [None] * len(PLATFORMLAR)

    def is_(i, p): sonuc[i] = platform_bak(*p)
    isler = [threading.Thread(target=is_, args=(i, p), daemon=True) for i, p in enumerate(PLATFORMLAR)]
    for x in isler: x.start()
    for x in isler: x.join(30)
    return {"platformlar": [s for s in sonuc if s]}


def yonetim_veri(sifre, ip):
    if len(ADMIN_SIFRE) < 12: raise Hata(424, "Yönetim kapalı: Render'da ADMIN_SIFRE (en az 12 karakter) tanımlı değil")
    simdi = time.time()
    with LA:
        for k in [k for k, v in ADM["basarisiz"].items() if not [t for t in v if simdi - t < 900]]: del ADM["basarisiz"][k]
        b = [t for t in ADM["basarisiz"].get(ip, []) if simdi - t < 900]
        ADM["genel"] = [t for t in ADM["genel"] if simdi - t < 900]
        if len(b) >= 5 or len(ADM["genel"]) >= 40: raise Hata(429, "Çok fazla hatalı deneme. 15 dakika sonra tekrar dene")
    if not hmac.compare_digest(hashlib.sha256(sifre.encode()).digest(), hashlib.sha256(ADMIN_SIFRE.encode()).digest()):
        with LA: ADM["basarisiz"][ip] = b + [simdi]; ADM["genel"].append(simdi)
        raise Hata(401, "Şifre yanlış")
    yoklama_tetikle()
    with LA:
        olaylar = list(OLAYLAR); cihazlar = {k: dict(v) for k, v in CIHAZ.items()}
        hafta = dict(HAFTA); kd = {k: dict(v) for k, v in KD.items()}
    with L:
        simdi_tr = tr_gun(simdi)
        hak = {}
        for a, n in HAK.items():
            if a.startswith(simdi_tr + "|"): hak[a.split("|")[1]] = hak.get(a.split("|")[1], 0) + n
        v = max(KAYIT.values(), key=lambda x: x["ts"]) if KAYIT else None
        tunel = "yok" if not v else ("kapali" if v["kapali"] or simdi - v["ts"] > CANLI else "acik")
        son_gorulme = int(v["ts"]) if v else 0
        uy, uyv = dict(UYAN), dict(UYAN_V)
    bugun = {"gorsel3d": 0, "voxerameta": 0, "PC": 0, "Android": 0, "red": 0, "iade": 0, "cihaz": set()}
    gunluk = {}
    for o in olaylar:
        g = tr_gun(o["t"])
        if o["tur"] == "hak_al" and o["s"] in ("gorsel3d", "voxerameta"):
            x = gunluk.setdefault(g, {"gorsel3d": 0, "voxerameta": 0, "cihaz": set()}); x[o["s"]] += 1; x["cihaz"].add(o["i"])
            if g == simdi_tr: bugun[o["s"]] += 1; bugun[tip(o["i"])] += 1; bugun["cihaz"].add(o["i"])
        elif g == simdi_tr and o["tur"] == "red": bugun["red"] += 1
        elif g == simdi_tr and o["tur"] == "iade": bugun["iade"] += 1
    bugun["cihaz"] = len(bugun["cihaz"])
    hb = hafta_basi()
    return {
        "simdi": int(simdi), "saat_ici": calisma_saati(), "acilis": ACILIS, "kapanis": KAPANIS,
        "limit": {"PC": HAK_PC, "Android": HAK_ANDROID},
        "servis": {
            "gorsel3d": {"kaggle": kd["gorsel3d"]["d"], "kontrol": int(kd["gorsel3d"]["ts"]), "tunel": tunel, "son_gorulme": son_gorulme, "uyaniyor": uy["calisiyor"], "hata": uy["hata"], "kernel": KAGGLE_KERNEL},
            "stylemeta": {"kaggle": kd["stylemeta"]["d"]},
            "voxerameta": {"kaggle": kd["voxerameta"]["d"], "kontrol": int(kd["voxerameta"]["ts"]), "uyaniyor": uyv["calisiyor"], "hata": uyv["hata"], "kernel": KAGGLE_KERNEL_V},
        },
        "hafta": {"baslangic": int(hb.timestamp()), "bitis": int((hb + timedelta(days=7)).timestamp()), "limit_saat": KAGGLE_HAFTALIK_SAAT,
                  "gorsel3d_saat": round(hafta["gorsel3d"] / 3600, 2), "voxerameta_saat": round(hafta["voxerameta"] / 3600, 2), "stylemeta_saat": round(hafta["stylemeta"] / 3600, 2)},
        "bugun": bugun,
        "gunluk": [{"gun": g, "gorsel3d": x["gorsel3d"], "voxerameta": x["voxerameta"], "cihaz": len(x["cihaz"])} for g, x in sorted(gunluk.items())[-7:]],
        "cihazlar": sorted([{"id": k, "tip": tip(k), "ilk": c["ilk"], "son": c["son"], "gorsel3d": c["gorsel3d"], "voxerameta": c["voxerameta"],
                             "bugun": hak.get(k, 0), "limit": HAK_ANDROID if k.startswith("and-") else HAK_PC} for k, c in cihazlar.items()], key=lambda x: -x["son"])[:300],
        "olaylar": olaylar[-200:][::-1],
    }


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


def admin_mi(g):
    a = os.environ.get("ADMIN_KEY", "")
    return len(a) >= 16 and hmac.compare_digest(a.encode(), str(g.get("admin", "")).encode())


def hak_durumu(ist, degistir=0, servis="gorsel3d", admin=False):
    """Çağıran L kilidini tutmalı. degistir: +1 hak al, -1 iade. Döner: {limit, kullanilan, kalan}"""
    gun = tr_simdi().strftime("%Y-%m-%d")
    for k in [k for k in HAK if not k.startswith(gun)]: del HAK[k]      # eski günler silinir
    limit = HAK_ANDROID if ist.startswith("and-") else HAK_PC
    if admin: return {"limit": 999999, "kullanilan": 0, "kalan": 999999}
    a = gun + "|" + ist + "|" + servis          # her uygulama için ayrı hak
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


SIRADA = {}                 # kernel -> ilk "queued" görüldüğü an
SIRADA_SINIR = 15 * 60      # bundan uzun sırada kalan defter diğer uygulamaları kilitlemez


def gpu_tutuyor(servis):
    kernel = kernel_adi(servis)
    d = kaggle_durum(kernel)
    if d == "running": return True
    return d == "queued" and time.time() - SIRADA.get(kernel, time.time()) < SIRADA_SINIR


def kaggle_durum(kernel=None):
    """not defterinin son çalışma durumu: 'queued' | 'running' | 'complete' | 'error' ... (alınamazsa None)"""
    try:
        sahip, _, ad = (kernel or KAGGLE_KERNEL).partition("/")
        d = kaggle_istek("/kernels/status?" + urllib.parse.urlencode({"userName": sahip, "kernelSlug": ad}), zaman=30)
        durum = str(d.get("status", "")).lower().replace("kernelworkerstatus.", "") or None
        if durum == "queued": SIRADA.setdefault(kernel or KAGGLE_KERNEL, time.time())
        elif durum: SIRADA.pop(kernel or KAGGLE_KERNEL, None)
        return durum
    except Exception:
        return None


def kernel_adi(servis):
    return {"voxerameta": KAGGLE_KERNEL_V, "stylemeta": KAGGLE_KERNEL_S}.get(servis, KAGGLE_KERNEL)


def stylemeta_baslat():
    with open(NOTEBOOK_S, encoding="utf-8") as f: metin = f.read()
    token = hashlib.sha256(("stylemeta-worker|" + KAPI_SECRET).encode()).hexdigest()
    metin = metin.replace("__RENDER_URL__", STYLEMETA_URL).replace("__WORKER_TOKEN__", token)
    d = kaggle_istek("/kernels/push", {
        "slug": KAGGLE_KERNEL_S, "newTitle": KAGGLE_KERNEL_S.partition("/")[2], "text": metin, "language": "python",
        "kernelType": "notebook", "isPrivate": True, "enableGpu": True, "enableInternet": True, "datasetDataSources": [KAGGLE_DATASET_S],
        "competitionDataSources": [], "kernelDataSources": [], "modelDataSources": [], "categoryIds": []})
    if d.get("error"): raise RuntimeError("Kaggle: " + str(d["error"])[:300])
    ADM["izle_kadar"] = max(ADM["izle_kadar"], time.time() + 3 * 3600); ADM["yoklama"] = 0.0
    olay("kaggle_baslat", "stylemeta", "", "not defteri gönderildi")


def stylemeta_kapi(ist):
    """StyleMeta Render'ı için yalnızca uyandırma (hak sayacı StyleMeta sunucusunda)."""
    if not calisma_saati(): olay("red", "stylemeta", ist, "çalışma saati dışı"); raise Hata(403, KAPALI_MESAJ)
    if not ((KAGGLE_USER and KAGGLE_KEY) or KAGGLE_TOKEN): raise Hata(424, "Görsel3D Render'da KAGGLE_USERNAME / KAGGLE_KEY eksik")
    if not STYLEMETA_URL: raise Hata(424, "Görsel3D Render'da STYLEMETA_RENDER_URL eksik")
    if not os.path.exists(NOTEBOOK_S): raise Hata(424, "kaggle_stylemeta.ipynb sunucu klasöründe yok")
    with L_S:                               # aynı anda iki istek iki kez başlatmasın
        if kaggle_durum(KAGGLE_KERNEL_S) in ("queued", "running"): return {"durum": "acik"}
        if time.time() - UYAN_S["ts"] < 120: return {"durum": "uyaniyor"}
        if baska_servis_mesgul("stylemeta"): olay("red", "stylemeta", ist, "GPU meşgul"); raise Hata(409, MESGUL_MESAJ["stylemeta"])
        try: stylemeta_baslat()
        except Exception as e:
            olay("hata", "stylemeta", "", str(e)); raise Hata(424, str(e)[:300])
        UYAN_S["ts"] = time.time()
    olay("uyandir", "stylemeta", ist, "uyandırma başlatıldı")
    return {"durum": "uyaniyor"}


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
    ADM["izle_kadar"] = max(ADM["izle_kadar"], time.time() + 3 * 3600); ADM["yoklama"] = 0.0
    olay("kaggle_baslat", "voxerameta" if v else "gorsel3d", "", "not defteri gönderildi")


def baska_servis_mesgul(servis):
    """GPU tek: öbür servisin not defteri sırada/çalışıyorsa bu servis başlatılmaz"""
    return any(gpu_tutuyor(s) for s in ("gorsel3d", "voxerameta", "stylemeta") if s != servis)


_MESGUL = "Sistem şu an başka bir uygulama için kullanılıyor. Birkaç dakika sonra tekrar dene"
MESGUL_MESAJ = {"gorsel3d": _MESGUL, "voxerameta": _MESGUL, "stylemeta": _MESGUL}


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
        mesgul = str(e) in MESGUL_MESAJ.values()
        if mesgul:
            if time.time() - ADM.get("son_sirada", 0) > 120: ADM["son_sirada"] = time.time(); olay("sirada", "gorsel3d", "", "Diğer uygulama bitince başlayacak (sırada bekliyor)")
        else: olay("hata", "gorsel3d", "", str(e))
        with L: UYAN.update(hata=str(e)[:300], ts=0.0, mesgul=mesgul)
    finally:
        with L: UYAN["calisiyor"] = False


def uyandir_voxera():
    try:
        d = kaggle_durum(KAGGLE_KERNEL_V)
        if d in ("queued", "running"): return              # zaten açılıyor/çalışıyor
        kaggle_baslat("voxerameta")
    except Exception as e:
        olay("hata", "voxerameta", "", str(e))
        with L: UYAN_V.update(hata=str(e)[:300], ts=0.0)
    finally:
        with L: UYAN_V["calisiyor"] = False


def kapi(yol, g, gizli):
    """VoxeraMeta'nın Render sunucusu için kapı: çalışma saati + günlük hak + tek GPU kuralı + Kaggle uyandırma"""
    if not KAPI_SECRET: raise Hata(424, "Kapı ayarlı değil: Render'da KAPI_SECRET eksik")
    if not hmac.compare_digest(hashlib.sha256(gizli.encode()).digest(), hashlib.sha256(KAPI_SECRET.encode()).digest()): raise Hata(401, "Yetkisiz")
    ist = str(g.get("istemci", ""))
    if yol == "/kapi/stylemeta": return stylemeta_kapi(ist[:64])
    if not ANAHTAR.fullmatch(ist): raise Hata(400, "Geçersiz cihaz kimliği")
    if yol == "/kapi/durum":
        with L: return {"calisiyor": UYAN_V["calisiyor"], "hata": UYAN_V["hata"], "hak": hak_durumu(ist, servis="voxerameta", admin=admin_mi(g))}
    if yol == "/kapi/iade":
        with L: r = hak_durumu(ist, -1, "voxerameta", admin_mi(g))
        olay("iade", "voxerameta", ist, f"kalan {r['kalan']}"); return r
    if yol != "/kapi/baslat": raise Hata(404, "Yok")
    if not calisma_saati(): olay("red", "voxerameta", ist, "çalışma saati dışı"); raise Hata(403, KAPALI_MESAJ, {"dialog": "saat"})
    uyandir = bool(g.get("uyandir"))
    if uyandir:
        if not ((KAGGLE_USER and KAGGLE_KEY) or KAGGLE_TOKEN): raise Hata(424, "Uyandırma ayarlı değil: Render'da KAGGLE_USERNAME / KAGGLE_KEY eksik")
        if not os.path.exists(NOTEBOOK_V): raise Hata(424, "kaggle_voxera.ipynb dosyası sunucu klasöründe yok")
        if not VOXERA_SECRET: raise Hata(424, "Render'da VOXERA_COLAB_SECRET eksik")
        if baska_servis_mesgul("voxerameta"): olay("red", "voxerameta", ist, "GPU Görsel3D'de meşgul"); raise Hata(409, MESGUL_MESAJ["voxerameta"], {"dialog": "mesgul"})   # hak harcanmadan reddedilir
    try:
        with L: hk = hak_durumu(ist, 1, "voxerameta", admin_mi(g))
    except Hata:
        olay("red", "voxerameta", ist, "günlük hak doldu"); raise
    olay("hak_al", "voxerameta", ist, f"kalan {hk['kalan']}")
    if uyandir:
        with L:
            if not UYAN_V["calisiyor"] and time.time() - UYAN_V["ts"] > 180:
                UYAN_V.update(ts=time.time(), hata="", calisiyor=True)
                threading.Thread(target=uyandir_voxera, daemon=True).start()
                olay("uyandir", "voxerameta", ist, "uyandırma başlatıldı")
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
            if yeni_oturum: ISTEMCI.pop(k, None); olay("tunel", "gorsel3d", "", "sistem açıldı")      # servis yeniden açıldı: önceki onaylar geçersiz, herkes yeniden onaylar
            UYAN["ts"] = 0.0                          # servis ayağa kalktı: bekleme süresi biter (kapanınca yeniden uyandırılabilir)
            KAYIT[k] = {"adres": adres, "sifre": sifre, "konu": konu, "oturum": oturum, "ts": simdi, "kapali": False,
                        "olay": oturum + (":" + str(int(simdi)) if yeni_oturum and eski and eski["oturum"] == oturum else "")}
            return {"ok": True}
        if yol == "/colab/kapat":
            if k in KAYIT:
                if not KAYIT[k]["kapali"]: olay("tunel", "gorsel3d", "", "sistem kapandı")
                KAYIT[k].update(kapali=True, ts=simdi)
            UYAN["ts"] = 0.0
            return {"ok": True}
        if yol == "/pc/bak":
            v = KAYIT.get(k)
            uy = {"calisiyor": UYAN["calisiyor"], "hata": UYAN["hata"], "mesgul": bool(UYAN.get("mesgul"))}
            ist = str(g.get("istemci", ""))
            hk = hak_durumu(ist, admin=admin_mi(g)) if ANAHTAR.fullmatch(ist) else None
            if not v: return {"durum": "yok", "uyanma": uy, "hak": hk}
            if v["kapali"] or simdi - v["ts"] > CANLI: return {"durum": "kapali", "olay": v["olay"], "uyanma": uy, "hak": hk}
            return {"durum": "acik", "adres": v["adres"], "olay": v["olay"], "uyanma": uy, "hak": hk}      # şifre/konu PC'lere verilmez
        if yol == "/pc/hak":
            ist, islem, servis = str(g.get("istemci", "")), str(g.get("islem", "bak")), str(g.get("servis", "gorsel3d"))
            if not ANAHTAR.fullmatch(ist): raise Hata(400, "Geçersiz istemci")
            if servis not in SERVISLER or islem not in ("bak", "al", "iade"): raise Hata(400, "Geçersiz istek")
            if islem == "al" and not calisma_saati(): olay("red", servis, ist, "çalışma saati dışı"); raise Hata(403, KAPALI_MESAJ, {"dialog": "saat"})
            try: r = hak_durumu(ist, {"bak": 0, "al": 1, "iade": -1}[islem], servis, admin_mi(g))
            except Hata: olay("red", servis, ist, "günlük hak doldu"); raise
            if islem == "al": olay("hak_al", servis, ist, f"kalan {r['kalan']}")
            elif islem == "iade": olay("iade", servis, ist, f"kalan {r['kalan']}")
            return r
        if yol == "/pc/uyandir":
            if not calisma_saati(): raise Hata(403, KAPALI_MESAJ)
            v = KAYIT.get(k)
            if v and not v["kapali"] and simdi - v["ts"] <= CANLI: return {"durum": "acik"}
            if UYAN["calisiyor"] or simdi - UYAN["ts"] < UYANMA_BEKLE: return {"durum": "uyaniyor"}
            if not ((KAGGLE_USER and KAGGLE_KEY) or KAGGLE_TOKEN): raise Hata(424, "Uyandırma ayarlı değil: Render'da KAGGLE_USERNAME / KAGGLE_KEY eksik")      # 5xx değil: PC "sunucuya ulaşılamadı" sanmasın
            if not notebook_var(): raise Hata(424, "Uyandırma ayarlı değil: kaggle_notebook.ipynb dosyası GitHub'daki sunucu klasöründe (server.py ile aynı yerde) yok")
            UYAN.update(ts=simdi, hata="", calisiyor=True, mesgul=False)
            threading.Thread(target=uyandir_is, args=(k,), daemon=True).start()
            olay("uyandir", "gorsel3d", "", "uyandırma başlatıldı")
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

    def yonetim_sayfa(s):
        try:
            with open(ADMIN_HTML, "rb") as f: b = f.read()
        except OSError: return s.yanit(404, {"hata": "Yok"})
        s.send_response(200); s.send_header("Content-Type", "text/html; charset=utf-8"); s.send_header("Content-Length", str(len(b)))
        s.send_header("Cache-Control", "no-store"); s.send_header("X-Robots-Tag", "noindex, nofollow"); s.send_header("Referrer-Policy", "no-referrer")
        s.end_headers(); s.wfile.write(b)

    def do_GET(s):
        if s.path in ("/", "/saglik"): return s.yanit(200, b'{"ok":true,"app":"Gorsel3D"}')
        if s.path == "/app": s.send_response(301); s.send_header("Location", "/app/"); s.send_header("Content-Length", "0"); s.end_headers(); return
        if s.path.startswith("/app/"): return s.statik()
        if s.path.split("?")[0] in ("/yonetim", "/yonetim/"): return s.yonetim_sayfa()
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
            if s.path == "/yonetim/veri": return s.yanit(200, yonetim_veri(s.headers.get("X-Admin-Sifre", ""), (s.headers.get("X-Forwarded-For") or s.client_address[0]).split(",")[-1].strip()))
            if s.path == "/yonetim/platformlar":
                yonetim_veri(s.headers.get("X-Admin-Sifre", ""), (s.headers.get("X-Forwarded-For") or s.client_address[0]).split(",")[-1].strip())   # şifre denetimi
                return s.yanit(200, platform_veri())
            if s.path.startswith("/kapi/"): s.yanit(200, kapi(s.path, g, s.headers.get("X-Kapi-Secret", "")))
            else: s.yanit(200, isle(s.path, g))
        except Hata as e: s.yanit(e.kod, {"hata": str(e), **e.ek})
        except Exception: s.yanit(500, {"hata": "Sunucu hatası"})


hak_yukle()
admin_yukle()
threading.Thread(target=izleyici, daemon=True).start()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", port), Istek).serve_forever()
