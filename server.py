# Gorsel3D aracı sunucu (Render ücretsiz plan için). Yalnızca Python standart kütüphanesi.
#
# Colab  -> POST /colab/ac     {anahtar, adres, sifre, konu, oturum}   (açılışta ve her ~60 sn'de bir "ben buradayım")
# Colab  -> POST /colab/kapat  {anahtar}
# PC/App -> POST /pc/bak       {anahtar}  ->  {durum: yok|acik|kapali, adres, olay}   (Colab şifresi PC'lere verilmez)
# PC/App -> POST /pc/onay      {anahtar, istemci, hash}   (hash = PC'nin kendi gizli anahtarının SHA-256'sı)
# Colab  -> POST /colab/istemciler {anahtar} -> {hashler: [...]}   (Colab yalnızca onaylı PC'leri kabul eder)
#
# Eşleştirme anahtarını uygulama üretir; sunucu yalnızca SHA-256 özetini saklar. Kayıtlar bellekte tutulur
# (Render yeniden başlarsa Colab bir sonraki "buradayım" çağrısında kaydı kendisi yeniler).
import hashlib, json, os, re, threading, time
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CANLI = 150            # sn: bu süredir "buradayım" gelmediyse Colab kapalı sayılır
SAKLA = 24 * 3600      # sn: bu süreden eski kayıtlar silinir
MAKS_KAYIT = 2000
MAKS_GOVDE = 4096
DAKIKA_LIMIT = 90      # IP başına dakikada en fazla istek

KAYIT, ISTEMCI, LIM, L = {}, {}, defaultdict(deque), threading.Lock()   # ISTEMCI: anahtar -> {istemci_id: sifre_ozeti}
OZET = re.compile(r"[0-9a-f]{64}")
MAKS_ISTEMCI = 500
ANAHTAR = re.compile(r"[A-Za-z0-9_-]{16,64}")
KISA = re.compile(r"[A-Za-z0-9_-]{0,80}")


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
            if yeni_oturum: ISTEMCI.pop(k, None)      # Colab yeniden açıldı: önceki onaylar geçersiz, herkes yeniden onaylar
            KAYIT[k] = {"adres": adres, "sifre": sifre, "konu": konu, "oturum": oturum, "ts": simdi, "kapali": False,
                        "olay": oturum + (":" + str(int(simdi)) if yeni_oturum and eski and eski["oturum"] == oturum else "")}
            return {"ok": True}
        if yol == "/colab/kapat":
            if k in KAYIT: KAYIT[k].update(kapali=True, ts=simdi)
            return {"ok": True}
        if yol == "/pc/bak":
            v = KAYIT.get(k)
            if not v: return {"durum": "yok"}
            if v["kapali"] or simdi - v["ts"] > CANLI: return {"durum": "kapali", "olay": v["olay"]}
            return {"durum": "acik", "adres": v["adres"], "olay": v["olay"]}      # şifre/konu PC'lere verilmez
        if yol == "/pc/onay":
            v = KAYIT.get(k)
            ist, ozet = str(g.get("istemci", "")), str(g.get("hash", ""))
            if not v or v["kapali"] or simdi - v["ts"] > CANLI: raise Hata(409, "Colab açık değil")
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
