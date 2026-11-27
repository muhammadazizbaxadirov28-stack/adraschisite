# Adraschi amaki - do'kon sayti. Ishga tushirish: python app.py
import base64, getpass, hashlib, hmac, json, os, re, secrets, sqlite3, struct, sys, threading, time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "data.db")
BACKUPS = os.path.join(BASE, "backups")
LOCK = threading.RLock()
SESSIONS, FAILS = {}, {}
db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.execute("PRAGMA synchronous=FULL")
with db:
    db.execute("CREATE TABLE IF NOT EXISTS items(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, pos INTEGER, data TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS images(id TEXT PRIMARY KEY, body BLOB)")
    db.execute("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")

def get(k, default=None):
    r = db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(r[0]) if r else default

def put(k, v):
    db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v)))

def items(kind):
    rows = db.execute("SELECT id,data FROM items WHERE kind=? ORDER BY pos,id", (kind,))
    return [dict(json.loads(d), id=i) for i, d in rows]

def add(kind, data):
    pos = db.execute("SELECT COALESCE(MAX(pos),0)+1 FROM items WHERE kind=?", (kind,)).fetchone()[0]
    return db.execute("INSERT INTO items(kind,pos,data) VALUES(?,?,?)", (kind, pos, json.dumps(data))).lastrowid

def backup(tag):
    os.makedirs(BACKUPS, exist_ok=True)
    path = os.path.join(BACKUPS, "%s-%s-%s.db" % (tag, datetime.now().strftime("%Y%m%d-%H%M%S"), secrets.token_hex(2)))
    with LOCK:
        copy = sqlite3.connect(path)
        db.backup(copy)
        copy.close()
        old = sorted((f for f in os.listdir(BACKUPS) if f.startswith(tag + "-")), reverse=True)[30:]
        for f in old:
            os.remove(os.path.join(BACKUPS, f))
    return path

def daily_backup():
    day = datetime.now().strftime("%Y%m%d")
    if not os.path.isdir(BACKUPS) or not any(f.startswith("daily-" + day) for f in os.listdir(BACKUPS)):
        backup("daily")

def hash_pw(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200000).hex()

def set_password(pw):
    salt = secrets.token_hex(16)
    put("pw", [salt, hash_pw(pw, salt)])

def valid_pw(pw):
    return bool(re.fullmatch(r"B[0-9]{8,30}", pw))

def totp(secret, step):
    h = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    o = h[-1] & 15
    return "%06d" % ((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 1000000)

def check_otp(code):
    now = int(time.time() // 30)
    for step in (now - 1, now, now + 1):
        if step > get("otp_last", 0) and hmac.compare_digest(totp(get("otp"), step).encode(), code.encode()):
            put("otp_last", step)
            return True
    return False

def setup():
    with db:
        if get("seeded") is None:
            for name, ru, en, locked, cloud in [
                ("Milliy materiallar", "Национальные ткани", "National fabrics", 0, 1),
                ("Milliy kiyimlar", "Национальная одежда", "National clothing", 0, 0),
                ("Exclusive", "Exclusive", "Exclusive", 1, 0),
                ("Suvenirlar", "Сувениры", "Souvenirs", 0, 1),
                ("Qimmatbaho tovarlar", "Премиум товары", "Premium goods", 1, 0)]:
                add("cat", {"uz": name, "ru": ru, "en": en, "parent": 0, "locked": locked, "cloud": cloud, "code": ""})
            put("settings", {"phone": "+998 97 788-88-84", "tg": "adraschi", "ig": "", "channels": "",
                             "tags": "", "address_uz": "", "address_ru": "", "address_en": "",
                             "delivery_uz": "", "delivery_ru": "", "delivery_en": ""})
            put("seeded", 1)
    if get("pw") is None or "--reset" in sys.argv:
        print("\nAdmin parol yarating: B harfi + kamida 8 ta raqam (yozayotganda ko'rinmaydi).")
        while True:
            pw = getpass.getpass("Parol: ")
            if valid_pw(pw) and pw == getpass.getpass("Parolni takrorlang: "):
                break
            print("Noto'g'ri format yoki parollar mos emas.")
        key = base64.b32encode(secrets.token_bytes(20)).decode()
        with db:
            set_password(pw)
            put("otp", key)
            put("otp_last", 0)
        print("\nGoogle Authenticator > + > 'Sozlash kalitini kiritish' (vaqtga asoslangan).")
        print("KALIT:", key, "\nBu kalitni hech kimga bermang.\n")
        input("Kalitni telefonga kiritgach, Enter bosing...")

def clean_text(v, n=3000):
    return str(v if v is not None else "").strip()[:n]

def number(v):
    if v in (None, ""):
        return None
    x = float(str(v).replace(" ", "").replace(",", "."))
    if not 0 <= x <= 1e12:
        raise ValueError("Narx noto'g'ri")
    return x

def need(ok, msg):
    if not ok:
        raise ValueError(msg)

def clean_item(kind, d, item_id):
    cats = {c["id"]: c for c in items("cat")}
    out = {k: clean_text(d.get(k), 150) for k in ("uz", "ru", "en")}
    need(out["uz"], "O'zbekcha nomi bo'sh")
    if kind == "cat":
        parent = int(d.get("parent") or 0)
        if parent:
            need(parent in cats and not cats[parent]["parent"] and parent != item_id, "Katta bo'lim noto'g'ri")
            need(not any(c["parent"] == item_id for c in cats.values() if item_id), "Ichida kichik bo'limlar bor")
        out.update(parent=parent, code=clean_text(d.get("code"), 50),
                   locked=int(bool(d.get("locked"))) if not parent else 0, cloud=int(bool(d.get("cloud"))))
        return out
    for k in ("text_uz", "text_ru", "text_en"):
        out[k] = clean_text(d.get(k))
    imgs = [str(i) for i in d.get("images") or []]
    need(all(db.execute("SELECT 1 FROM images WHERE id=?", (i,)).fetchone() for i in imgs), "Rasm topilmadi")
    if kind == "product":
        need(int(d.get("cat") or 0) in cats, "Bo'limni tanlang")
        need(len(imgs) >= 1, "Kamida 1 ta rasm yuklang")
        price, sale = number(d.get("price")), number(d.get("sale"))
        need(sale is None or (price is not None and sale < price), "Aksiya narxi asosiy narxdan kichik bo'lsin")
        out.update(cat=int(d["cat"]), price=price, sale=sale, unit="metr" if d.get("unit") == "metr" else "dona")
    else:
        until = clean_text(d.get("until"), 10)
        if until:
            datetime.strptime(until, "%Y-%m-%d")
        out["until"] = until
    out["images"] = imgs
    return out

def public_data(codes):
    cats = items("cat")
    by_id = {c["id"]: c for c in cats}
    opened, used = set(), set()
    for c in cats:
        if c["locked"] and c["code"]:
            for code in codes:
                if hmac.compare_digest(c["code"].encode(), code.encode()):
                    opened.add(c["id"])
                    used.add(code)
    def visible(cid):
        c = by_id.get(cid)
        if not c:
            return False
        top = by_id.get(c["parent"], c)
        return not top["locked"] or top["id"] in opened
    today = datetime.now(timezone(timedelta(hours=5))).strftime("%Y-%m-%d")
    shown = []
    for c in cats:
        x = {k: v for k, v in c.items() if k != "code"}
        x["open"] = visible(c["id"])
        if not c["parent"] or x["open"]:
            shown.append(x)
    return {"cats": shown, "settings": get("settings"), "wrong": any(c not in used for c in codes),
            "products": [p for p in items("product") if visible(p["cat"])][::-1],
            "news": [n for n in items("news") if not n["until"] or n["until"] >= today][::-1]}

def limited(key, limit, window):
    now = time.time()
    FAILS[key] = [t for t in FAILS.get(key, []) if now - t < window]
    return len(FAILS[key]) >= limit

def hit(key):
    FAILS.setdefault(key, []).append(time.time())

class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def send(self, code, body, ctype="application/json", cache="no-store"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        for k, v in [("Content-Type", ctype), ("Content-Length", str(len(body))), ("Cache-Control", cache),
                     ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                     ("Referrer-Policy", "no-referrer")]:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            return self.send(200, PAGE.encode(), "text/html; charset=utf-8")
        if path.startswith("/img/"):
            with LOCK:
                r = db.execute("SELECT body FROM images WHERE id=?", (path[5:],)).fetchone()
            if r:
                return self.send(200, r[0], "image/jpeg", "private, max-age=86400")
        self.send(404, {"error": "Topilmadi"})

    def ip(self):
        ip = self.client_address[0]
        if ip == "127.0.0.1" and self.headers.get("X-Forwarded-For"):
            ip = self.headers["X-Forwarded-For"].split(",")[-1].strip()
        return ip

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length") or 0)
            admin = self.path.startswith("/api/admin/")
            token = self.headers.get("X-Token", "")
            authed = SESSIONS.get(token, 0) > time.time()
            if admin and not authed:
                return self.send(401, {"error": "Qayta kiring"})
            if not 0 <= size <= (15_000_000 if admin else 60_000):
                return self.send(413, {"error": "Hajm juda katta"})
            d = json.loads(self.rfile.read(size) or b"{}")
            need(isinstance(d, dict), "Noto'g'ri so'rov")
            with LOCK:
                with db:
                    code, result = self.api(self.path, d, token)
            if isinstance(result, bytes):
                return self.send(code, result, "application/octet-stream")
            self.send(code, result)
        except (ValueError, KeyError, TypeError) as e:
            self.send(400, {"error": str(e)})
        except Exception as e:
            print("XATO:", repr(e))
            self.send(500, {"error": "Server xatosi"})

    def api(self, path, d, token):
        ip, ok = self.ip(), (200, {"ok": True})
        if path == "/api/data":
            codes = [str(c)[:50] for c in (d.get("codes") or [])][:5]
            if codes and limited("code" + ip, 8, 600):
                return 429, {"error": "limit"}
            result = public_data(codes)
            if result["wrong"]:
                hit("code" + ip)
            return 200, result
        if path in ("/api/visit", "/api/order"):
            if limited(path + ip, 30, 600):
                return 429, {"error": "limit"}
            hit(path + ip)
            if path == "/api/visit":
                day = "visits:" + datetime.now().strftime("%Y-%m-%d")
                put(day, get(day, 0) + 1)
            else:
                need(clean_text(d.get("text")), "Bo'sh buyurtma")
                add("order", {"text": clean_text(d.get("text"), 6000), "via": clean_text(d.get("via"), 10),
                              "time": datetime.now(timezone(timedelta(hours=5))).strftime("%Y-%m-%d %H:%M")})
            return ok
        if path == "/api/login":
            if limited("login" + ip, 5, 600) or limited("login-all", 30, 600):
                return 429, {"error": "Ko'p urinish. 10 daqiqa kuting."}
            salt, good = get("pw")
            if hmac.compare_digest(hash_pw(str(d.get("password", "")), salt), good) and check_otp(str(d.get("otp", ""))):
                token = secrets.token_urlsafe(32)
                SESSIONS[token] = time.time() + 7200
                return 200, {"token": token}
            hit("login" + ip)
            hit("login-all")
            return 403, {"error": "Parol yoki kod noto'g'ri (yangi 6 xonali kodni kuting)"}
        action = path.replace("/api/admin/", "")
        if action == "all":
            visits = db.execute("SELECT substr(k,8),v FROM kv WHERE k LIKE 'visits:%' ORDER BY k DESC").fetchall()
            return 200, {"cats": items("cat"), "products": items("product"), "news": items("news"),
                         "orders": items("order")[::-1][:200], "settings": get("settings"),
                         "order_count": len(items("order")),
                         "visit_count": sum(int(v) for _, v in visits), "visits": visits[:30]}
        if action == "logout":
            SESSIONS.pop(token, None)
        elif action == "upload":
            raw = base64.b64decode(str(d["data"]).split(",")[-1], validate=True)
            need(raw[:3] == b"\xff\xd8\xff" and len(raw) < 5_000_000, "Faqat rasm yuklang")
            name = secrets.token_hex(16)
            db.execute("INSERT INTO images VALUES(?,?)", (name, raw))
            return 200, {"id": name}
        elif action in ("save", "delete", "move"):
            kind, item_id = d["kind"], int(d.get("id") or 0)
            need(kind in ("cat", "product", "news"), "Tur noto'g'ri")
            rows = items(kind)
            index = next((n for n, r in enumerate(rows) if r["id"] == item_id), None)
            need(index is not None or (action == "save" and not item_id), "Yozuv topilmadi")
            if action == "save":
                data = clean_item(kind, d["data"], item_id)
                if item_id:
                    db.execute("UPDATE items SET data=? WHERE id=?", (json.dumps(data), item_id))
                else:
                    add(kind, data)
            elif action == "delete":
                if kind == "cat":
                    need(not any(c["parent"] == item_id for c in rows) and
                         not any(p["cat"] == item_id for p in items("product")),
                         "Avval ichidagi kichik bo'lim va mahsulotlarni ko'chiring yoki o'chiring")
                backup("delete")
                db.execute("DELETE FROM items WHERE id=?", (item_id,))
            else:
                same = [r for r in rows if r.get("parent") == rows[index].get("parent")]
                a = next(n for n, r in enumerate(same) if r["id"] == item_id)
                b = a + (-1 if d["dir"] < 0 else 1)
                if 0 <= b < len(same):
                    x, y = same[a]["id"], same[b]["id"]
                    px, py = (db.execute("SELECT pos FROM items WHERE id=?", (i,)).fetchone()[0] for i in (x, y))
                    db.execute("UPDATE items SET pos=? WHERE id=?", (py, x))
                    db.execute("UPDATE items SET pos=? WHERE id=?", (px, y))
        elif action == "settings":
            put("settings", {k: clean_text(d["data"].get(k)) for k in get("settings")})
        elif action == "password":
            salt, good = get("pw")
            need(hmac.compare_digest(hash_pw(str(d.get("old", "")), salt), good), "Eski parol noto'g'ri")
            need(valid_pw(str(d.get("new", ""))), "Yangi parol: B + kamida 8 ta raqam")
            need(check_otp(str(d.get("otp", ""))), "6 xonali kod noto'g'ri yoki ishlatilgan")
            set_password(d["new"])
            SESSIONS.clear()
        elif action == "backup":
            file = backup("manual")
            with open(file, "rb") as f:
                return 200, f.read()
        else:
            return 404, {"error": "Topilmadi"}
        return ok

    def log_message(self, *args):
        pass

PAGE = r"""<!doctype html>
<html lang="uz"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Adraschi amaki</title><style>
*{box-sizing:border-box}body{margin:0;font:16px system-ui,sans-serif;background:#fbf5e9;color:#4a2e18;padding-bottom:80px}
header{display:flex;gap:8px;align-items:center;justify-content:space-between;padding:12px;background:#6b4226;color:#fff}header b{font-size:20px;margin-right:auto}
button,.btn{font:inherit;border:0;border-radius:12px;padding:9px 14px;background:#e9d3ae;color:#4a2e18;cursor:pointer;text-decoration:none;display:inline-block}
.green{background:#3f7d3a;color:#fff}.yellow{background:#f2c14e}.on{background:#3f7d3a;color:#fff}
input,textarea,select{font:inherit;width:100%;padding:9px;border:1px solid #cbb08a;border-radius:10px;margin:3px 0 10px;background:#fff;color:#4a2e18}
input[type=checkbox]{width:auto}main,.wrap{max-width:900px;margin:auto;padding:12px}
.row{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0;align-items:center}.cloud{border-radius:50px;box-shadow:0 0 0 4px #fff3d0}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:12px}
.card{background:#fff;border-radius:16px;padding:10px;box-shadow:0 2px 8px #6b422622;margin-bottom:10px;overflow-wrap:anywhere}.grid .card{margin:0}
.pics{display:flex;overflow-x:auto;gap:6px;scroll-snap-type:x mandatory}.pics img{min-width:0;flex:0 0 88%;aspect-ratio:1;object-fit:cover;border-radius:12px;scroll-snap-align:start;cursor:zoom-in}.pics img:only-child{flex-basis:100%}
s{opacity:.6}.price{color:#3f7d3a;font-weight:700}.pre{white-space:pre-wrap}
nav{position:fixed;bottom:0;left:0;right:0;display:flex;background:#fff;border-top:2px solid #e9d3ae;padding:8px;gap:6px;z-index:2}nav button{flex:1;padding:10px 2px}
.modal{position:fixed;inset:0;background:#0008;z-index:5;overflow:auto;padding:16px}.modal>div{max-width:520px;margin:auto;background:#fbf5e9;border-radius:18px;padding:16px;overflow-wrap:anywhere}
.modal img{max-width:100%;border-radius:12px}.thumbs{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}.thumbs img{width:100%;aspect-ratio:1;object-fit:cover;border:4px solid transparent;cursor:pointer}.thumbs img.on{border-color:#3f7d3a}
.mini{width:64px;height:64px;object-fit:cover;border-radius:8px}.qty{width:80px;margin:0;text-align:center}
#admin{position:fixed;inset:0;background:#fbf5e9;z-index:4;overflow:auto;display:none}
</style></head><body>
<header><b>Adraschi amaki</b><select id="lang" style="width:auto;margin:0"><option value="uz">UZ</option><option value="ru">RU</option><option value="en">EN</option></select></header>
<div id="site"><div class="row wrap"><button data-a="menu">☰</button><button data-a="cart" class="yellow" id="cartBtn" style="margin-left:auto"></button></div><main id="main"></main><nav id="nav"></nav></div>
<div id="admin"></div><div id="modal"></div>
<script>
const T={
uz:{guideT:"Xush kelibsiz!",guide:"1. Bo'limni tanlang.\n2. Mahsulot rasmlarini ko'ring.\n3. Savatga qo'shishni bosib, rasvetka va miqdorni tanlang.\n4. Savatdan buyurtmani Telegram yoki Instagram orqali yuboring.",start:"Tushunarli",catalog:"Katalog",news:"Yangiliklar",about:"Biz haqimizda",all:"Hammasi",add:"Savatga qo'shish",cart:"Savat",which:"Aynan qaysi biri?",pick:"Avval rasvetkani tanlang",qty:"Miqdori",dona:"dona",metr:"metr",ok:"Qo'shish",added:"Savatga qo'shildi",close:"Yopish",total:"Jami",clear:"Hammasini o'chirish",sure:"Ishonchingiz komilmi?",empty:"Hozircha bo'sh",sendTg:"Telegram orqali yuborish",sendIg:"Instagram orqali yuborish",agreed:"narxi kelishiladi",plus:"narxi kelishiladigan mahsulotlar",code:"Maxsus kod",enter:"Kirish",ask:"Kod olish uchun sotuvchiga murojaat qiling",wrong:"Kod noto'g meks",limit:"Ko'p urinish. Keyinroq qayta urinib ko'ring.",copied:"Havola nusxalandi, tugmaga bosing va sotuvchiga paste qilib bosib yuboring",manual:"Matnni belgilab nusxalang, so'ng sotuvchiga yuboring",goIg:"Instagram Direct'ga o'tish",goTg:"Telegramga o'tish",tgNote:"Matn nusxalandi. Telegramda tayyor matnni yuboring (ko'rinmasa, paste qiling).",noIg:"Instagram hali sozlanmagan",order:"Assalomu alaykum! Buyurtma:",variant:"Rasvetka",shop:"Do'kon",phone:"Telefon",channels:"Kanal va teglar",address:"Manzil",delivery:"Yetkazib berish",guideBtn:"Yo'riqnoma",latest:"Eng so'nggi yangilik",err:"Internet yoki server xatosi"},
ru:{guideT:"Добро пожаловать!",guide:"1. Выберите раздел.\n2. Посмотрите фото товара.\n3. Нажмите «В корзину», выберите расцветку и количество.\n4. Отправьте заказ из корзины через Telegram или Instagram.",start:"Понятно",catalog:"Каталог",news:"Новости",about:"О нас",all:"Все",add:"В корзину",cart:"Корзина",which:"Какой именно?",pick:"Сначала выберите расцветку",qty:"Количество",dona:"шт.",metr:"м",ok:"Добавить",added:"Добавлено в корзину",close:"Закрыть",total:"Итого",clear:"Удалить всё",sure:"Вы уверены?",empty:"Пока пусто",sendTg:"Отправить в Telegram",sendIg:"Отправить в Instagram",agreed:"цена договорная",plus:"товары с договорной ценой",code:"Специальный код",enter:"Войти",ask:"Чтобы получить код, обратитесь к продавцу",wrong:"Неверный код",limit:"Слишком много попыток. Попробуйте позже.",copied:"Ссылка скопирована, нажмите на кнопку, вставьте и отправьте продавцу",manual:"Выделите и скопируйте текст, затем отправьте продавцу",goIg:"Перейти в Instagram Direct",goTg:"Перейти в Telegram",tgNote:"Текст скопирован. Отправьте его в Telegram (если его не видно, вставьте).",noIg:"Instagram ещё не настроен",order:"Здравствуйте! Заказ:",variant:"Расцветка",shop:"Магазин",phone:"Телефон",channels:"Каналы и теги",address:"Адрес",delivery:"Доставка",guideBtn:"Инструкция",latest:"Последняя новость",err:"Ошибка сети или сервера"},
en:{guideT:"Welcome!",guide:"1. Choose a section.\n2. Look through product photos.\n3. Tap Add to cart, then choose a design and quantity.\n4. Send your order from the cart via Telegram or Instagram.",start:"Got it",catalog:"Catalog",news:"News",about:"About us",all:"All",add:"Add to cart",cart:"Cart",which:"Which one exactly?",pick:"Choose a design first",qty:"Quantity",dona:"pcs",metr:"m",ok:"Add",added:"Added to cart",close:"Close",total:"Total",clear:"Clear all",sure:"Are you sure?",empty:"Nothing here yet",sendTg:"Send via Telegram",sendIg:"Send via Instagram",agreed:"price on request",plus:"items priced on request",code:"Access code",enter:"Enter",ask:"Contact the seller to get a code",wrong:"Wrong code",limit:"Too many attempts. Try again later.",copied:"Link copied. Tap the button, then paste and send it to the seller",manual:"Select and copy the text, then send it to the seller",goIg:"Open Instagram Direct",goTg:"Open Telegram",tgNote:"Text copied. Send it in Telegram (paste it if it does not appear).",noIg:"Instagram is not set up yet",order:"Hello! My order:",variant:"Design",shop:"Shop",phone:"Phone",channels:"Channels and tags",address:"Address",delivery:"Delivery",guideBtn:"Guide",latest:"Latest news",err:"Network or server error"}};
const $=s=>document.querySelector(s), esc=v=>String(v??"").replace(/[&<>"']/g,c=>"&#"+c.charCodeAt(0)+";");
const load=(k,d,s)=>{try{return JSON.parse((s?sessionStorage:localStorage).getItem(k))??d}catch(e){return d}};
const save=(k,v,s)=>{try{(s?sessionStorage:localStorage).setItem(k,JSON.stringify(v))}catch(e){}};
let lang=load("lang","uz"), cart=load("cart",[]), codes=load("codes",[],1), D=null, view="catalog", big=0, small=0, chosen=null;
const t=k=>T[lang][k], L=(o,k="")=>o[k?k+"_"+lang:lang]||o[k?k+"_uz":"uz"]||"";
const money=n=>Number(n).toLocaleString("ru-RU")+" "+(lang=="uz"?"so'm":lang=="ru"?"сум":"UZS");
const now=p=>p.sale??p.price;
const priceHtml=p=>now(p)==null?"":(p.sale!=null?`<s>${money(p.price)}</s> `:"")+`<span class="price">${money(now(p))}</span>`;
const btn=(a,label,id="",cls="")=>`<button data-a="${a}" data-id="${esc(id)}" class="${cls}">${esc(label)}</button>`;
const pics=a=>a.length?`<div class="pics">${a.map(i=>`<img src="/img/${esc(i)}" data-a="zoom" data-id="${esc(i)}" loading="lazy" alt="">`).join("")}</div>`:"";
function modal(html){$("#modal").innerHTML=`<div class="modal"><div>${html}<div class="row">${btn("close",t("close"))}</div></div></div>`}
const close=()=>$("#modal").innerHTML="";
async function api(path,body,token){
  const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json","X-Token":token||""},body:JSON.stringify(body||{})});
  if(!r.ok){const e=new Error((await r.json().catch(()=>({}))).error||t("err"));e.status=r.status;throw e}
  return path.endsWith("/backup")?r.blob():r.json();
}
async function refresh(){D=await api("/api/data",{codes});render()}
const newsHtml=n=>`<div class="card">${pics(n.images)}<h3>${esc(L(n))}</h3><div class="pre">${esc(L(n,"text"))}</div></div>`;
function render(){
  document.documentElement.lang=lang;
  $("#nav").innerHTML=["catalog","news","about"].map(v=>btn("view",t(v),v,view==v?"on":"")).join("");
  $("#cartBtn").textContent=`🛒 ${t("cart")} (${cart.length})`;
  if(!D)return;
  if(view=="news")$("#main").innerHTML=D.news.map(newsHtml).join("")||t("empty");
  else if(view=="about")about(); else catalog();
}
function catalog(){
  const bigs=D.cats.filter(c=>!c.parent), cur=bigs.find(c=>c.id==big);
  if(!cur)big=small=0;
  let h=`<div class="row">${btn("big",t("all"),0,big?"":"on")}${bigs.map(c=>btn("big",(c.locked?(c.open?"🔓 ":"🔒 "):"")+L(c),c.id,(c.cloud?"cloud ":"")+(c.id==big?"on":""))).join("")}</div>`;
  if(cur&&!cur.open){
    $("#main").innerHTML=h+`<div class="card"><h3>🔒 ${esc(L(cur))}</h3><p>${t("ask")}</p><p><a class="btn" target="_blank" rel="noopener" href="https://t.me/${esc(D.settings.tg)}">Telegram @${esc(D.settings.tg)}</a> <a class="btn" href="tel:${esc(D.settings.phone.replace(/[^+\d]/g,""))}">${esc(D.settings.phone)}</a></p><input id="code" type="password" placeholder="${t("code")}">${btn("unlock",t("enter"),cur.id,"green")}</div>`;
    return;
  }
  const kids=D.cats.filter(c=>big&&c.parent==big);
  if(kids.length)h+=`<div class="row">${btn("small",t("all"),0,small?"":"on")}${kids.map(c=>btn("small",L(c),c.id,(c.cloud?"cloud ":"")+(c.id==small?"on":""))).join("")}</div>`;
  const ids=small?[small]:[big,...kids.map(c=>c.id)];
  const list=D.products.filter(p=>!big||ids.includes(p.cat));
  h+=`<h2>${t("catalog")}</h2><div class="grid">${list.map(p=>`<div class="card">${pics(p.images)}<h4>${esc(L(p))}</h4><p class="pre">${esc(L(p,"text"))}</p><p>${priceHtml(p)}</p>${btn("pick","🛒 "+t("add"),p.id,"green")}</div>`).join("")}</div>`;
  $("#main").innerHTML=h+(list.length?"":t("empty"));
}
function about(){
  const s=D.settings, link=(u,n)=>`<a class="btn" target="_blank" rel="noopener" href="${esc(u)}">${esc(n)}</a>`;
  const channels=s.channels.split("\n").map(x=>x.split("|").map(y=>y.trim())).filter(x=>/^https:\/\//.test(x[1]||"")).map(x=>link(x[1],x[0])).join(" ");
  $("#main").innerHTML=`<div class="card"><h2>${t("about")}</h2><p>${t("shop")}: <b>Adraschi amaki</b></p><p>${t("phone")}: <a href="tel:${esc(s.phone.replace(/[^+\d]/g,""))}">${esc(s.phone)}</a></p><p>${link("https://t.me/"+s.tg,"Telegram @"+s.tg)} ${s.ig?link("https://instagram.com/"+s.ig,"Instagram"):""}</p>${channels||s.tags?`<h4>${t("channels")}</h4><p>${channels}</p><p>${s.tags.split(/\s+/).filter(Boolean).map(g=>link("https://www.instagram.com/explore/tags/"+encodeURIComponent(g.replace(/^#/,""))+"/",g)).join(" ")}</p>`:""}${["address","delivery"].map(k=>L(s,k)?`<h4>${t(k)}</h4><p class="pre">${esc(L(s,k))}</p>`:"").join("")}</div>`;
}
function guide(first){
  $("#modal").innerHTML=`<div class="modal" style="${first?"background:#6b4226":""}"><div><select data-a="glang" style="width:auto">${["uz","ru","en"].map(x=>`<option value="${x}" ${x==lang?"selected":""}>${x.toUpperCase()}</option>`).join("")}</select><h2>${t("guideT")}</h2><p class="pre">${t("guide")}</p>${btn(first?"start":"close",t("start"),"","green")}</div></div>`;
}
const find=id=>D.products.find(p=>p.id==id);
function pick(p){
  chosen={p,img:p.images.length==1?p.images[0]:null};
  modal(`<h3>${esc(L(p))}</h3>${p.images.length>1?`<p><b>${t("which")}</b></p>`:""}<div class="thumbs">${p.images.map(i=>`<img src="/img/${esc(i)}" data-a="choose" data-id="${esc(i)}" class="${chosen.img==i?"on":""}" alt="">`).join("")}</div><p>${t("qty")} (${t(p.unit)})</p><div class="row">${btn("step","−",-1)}<input id="q" class="qty" inputmode="decimal" value="1">${btn("step","+",1)}${btn("confirm",t("ok"),"","green")}</div>`);
}
function fix(value,unit){
  let n=parseFloat(String(value).replace(",","."));
  if(!isFinite(n)||n<=0)n=1;
  n=Math.min(n,10000);
  return unit=="metr"?Math.max(0.1,Math.round(n*100)/100):Math.max(1,Math.round(n));
}
const stepped=(v,unit,dir)=>{const s=unit=="metr"?0.5:1, n=fix(v,unit)+dir*s;return n>0?fix(n,unit):fix(v,unit)};
const fresh=c=>{const p=find(c.pid);return p?{...c,p}:c};
function totals(){let sum=0,priced=0,other=0;for(const c of cart){const n=now(fresh(c).p);if(n==null)other++;else{sum+=n*c.qty;priced++}}
  return (priced?money(Math.round(sum)):t("agreed"))+(priced&&other?" + "+t("plus"):"")}
function showCart(){
  if(!cart.length)return modal(`<h2>${t("cart")}</h2><p>${t("empty")}</p>`);
  modal(`<h2>${t("total")}: ${esc(totals())}</h2><div class="row">${btn("clear",t("clear"))}</div>${cart.map((c,i)=>{const p=fresh(c).p;return `<div class="card row"><img class="mini" src="/img/${esc(c.img)}" alt=""><div style="flex:1"><b>${esc(L(p))}</b><br>${priceHtml(p)||t("agreed")}</div>${btn("cstep","−",i+":-1")}<input class="qty" data-a="cqty" data-id="${i}" inputmode="decimal" value="${c.qty}"> ${t(p.unit)}${btn("cstep","+",i+":1")}${btn("remove","✕",i)}</div>`}).join("")}<div class="row">${btn("send",t("sendTg"),"tg","green")}${btn("send",t("sendIg"),"ig","yellow")}</div>`);
}
const keep=()=>{save("cart",cart);render()};
function orderText(){
  return t("order")+"\n\n"+cart.map((c,i)=>{const p=fresh(c).p,n=now(p);return `${i+1}) ${L(p)}\n${t("variant")} #${p.images.indexOf(c.img)+1}: ${location.origin}/img/${c.img}\n${t("qty")}: ${c.qty} ${t(p.unit)}\n${n==null?t("agreed"):money(n)+" × "+c.qty+" = "+money(Math.round(n*c.qty))}`}).join("\n\n")+`\n\n${t("total")}: ${totals()}`;
}
function copySync(text){
  const a=document.createElement("textarea");
  a.value=text;
  a.style.position="fixed";
  a.style.left="-9999px";
  document.body.appendChild(a);
  a.focus();
  a.select();
  let ok=false;
  try{ ok=document.execCommand("copy"); }catch(e){}
  a.remove();
  return ok;
}
function send(via){
  if(via=="ig"&&!D.settings.ig)return alert(t("noIg"));
  const text=orderText();
  const url=via=="tg"?`https://t.me/${D.settings.tg}?text=${encodeURIComponent(text)}`:`https://ig.me/m/${D.settings.ig}`;
  const ok=copySync(text);
  api("/api/order",{via,text}).catch(()=>{});
  modal(`<p><b>${via=="ig"?t(ok?"copied":"manual"):t(ok?"tgNote":"manual")}</b></p><textarea rows="8" readonly>${esc(text)}</textarea><a class="btn green" target="_blank" rel="noopener" href="${esc(url)}">${t(via=="tg"?"goTg":"goIg")}</a>`);
}
const actions={
  menu:()=>modal(["catalog","news","about"].map(v=>`<p>${btn("view",t(v),v)}</p>`).join("")+btn("guide",t("guideBtn"))),
  guide:()=>guide(false), close,
  start:async()=>{save("seen",1);save("session",1,1);close();await refresh();api("/api/visit").catch(()=>{})},
  view:v=>{view=v;close();render();scrollTo(0,0)},
  big:id=>{big=+id;small=0;render()}, small:id=>{small=+id;render()},
  zoom:id=>modal(`<img src="/img/${esc(id)}" alt="">`),
  unlock:async id=>{
    const code=$("#code").value.trim(); if(!code)return;
    const data=await api("/api/data",{codes:[...codes,code]});
    if(!data.cats.find(c=>c.id==id)?.open)return alert(t("wrong"));
    codes=[...new Set([...codes,code])].slice(-5);save("codes",codes,1);D=data;render();
  },
  pick:id=>pick(find(id)),
  choose:id=>{chosen.img=id;document.querySelectorAll(".thumbs img").forEach(e=>e.classList.toggle("on",e.dataset.id==id))},
  step:d=>$("#q").value=stepped($("#q").value,chosen.p.unit,+d),
  confirm:()=>{
    if(!chosen.img)return alert(t("pick"));
    const p=chosen.p, q=fix($("#q").value,p.unit), same=cart.find(c=>c.pid==p.id&&c.img==chosen.img);
    if(same)same.qty=fix(same.qty+q,p.unit);else cart.push({pid:p.id,img:chosen.img,qty:q,p});
    keep();modal(`<h3>✅ ${t("added")}</h3>${btn("cart",t("cart"),"","yellow")}`);
  },
  cart:()=>showCart(),
  clear:()=>{if(confirm(t("sure"))){cart=[];keep();showCart()}},
  remove:i=>{cart.splice(+i,1);keep();showCart()},
  cstep:v=>{const [i,d]=v.split(":").map(Number),c=cart[i];if(!c)return;c.qty=stepped(c.qty,fresh(c).p.unit,d);keep();showCart()},
  send:id=>send(id),
  glang:v=>{lang=v;save("lang",lang);guide(!load("seen",0));render()}
};

let adminToken=load("atoken","",1), adminData=null, editImgs=[];

function adminUi(){
  $("#site").style.display="none";
  $("#admin").style.display="block";
  if(!adminToken){
    $("#admin").innerHTML=`<div class="wrap"><div class="card"><h2>Admin panel</h2><p>Parol (B + kamida 8 ta raqam):</p><input id="apw" type="password" placeholder="B12345678"><p>Google Authenticator (6 xonali kod):</p><input id="aotp" inputmode="numeric" maxlength="6" placeholder="000000"><div class="row"><button class="green" id="alogin">Kirish</button><button id="aback">Saytga qaytish</button></div><p id="aerr" style="color:#b00020"></p></div></div>`;
    $("#aback").onclick=()=>{$("#admin").style.display="none";$("#site").style.display="block";};
    $("#alogin").onclick=async()=>{
      $("#aerr").textContent="";
      try{
        const r=await api("/api/login",{password:$("#apw").value.trim(),otp:$("#aotp").value.trim()});
        adminToken=r.token;save("atoken",adminToken,1);loadAdmin();
      }catch(e){$("#aerr").textContent=e.message;}
    };
    return;
  }
  loadAdmin();
}

async function loadAdmin(){
  try{
    adminData=await api("/api/admin/all",{},adminToken);
    renderAdmin();
  }catch(e){
    adminToken="";save("atoken","",1);adminUi();
  }
}

function renderAdmin(){
  const d=adminData, s=d.settings||{};
  const bigCats=d.cats.filter(c=>!c.parent);
  const subCats=d.cats.filter(c=>c.parent);
  $("#admin").innerHTML=`
  <header><b>Admin — Adraschi amaki</b><div class="row" style="margin:0"><button class="yellow" id="alock">🔒 Qulflash</button><button id="aexit">Chiqish</button></div></header>
  <div class="wrap">
    <div class="card">
      <h3>📊 Analitika</h3>
      <p>Jami tashriflar: <b>${esc(d.visit_count)}</b> | Buyurtmalar soni: <b>${esc(d.order_count)}</b></p>
      <button class="btn" id="abackup">💾 Zaxira nusxa (Backup) yuklash</button>
    </div>

    <div class="card">
      <h3>📁 Bo'limlar (Katta, Kichik, Exclusive)</h3>
      <p><b>Yangi bo'lim qo'shish:</b></p>
      <input id="c_uz" placeholder="Nomi (UZ) *">
      <input id="c_ru" placeholder="Название (RU)">
      <input id="c_en" placeholder="Name (EN)">
      <select id="c_parent"><option value="0">Katta bo'lim (asosiy)</option>${bigCats.map(c=>`<option value="${c.id}">Kichik bo'lim -> ${esc(c.uz)}</option>`).join("")}</select>
      <input id="c_code" placeholder="Maxsus kirish kodi (faqat qulflangan bo'lim uchun)">
      <div class="row">
        <label><input type="checkbox" id="c_locked"> Kod bilan kirish (Exclusive/Maxfiy)</label>
        <label><input type="checkbox" id="c_cloud"> Bulutsimon ko'rinish</label>
      </div>
      <button class="green" id="c_add">Bo'limni saqlash</button>
      <hr>
      ${bigCats.map((c,idx)=>`
        <div class="card">
          <b>${idx===0?"":" "}${c.locked?"🔒 ":""}${esc(c.uz)}</b> ${c.cloud?"☁️":""} ${c.code?`(kod: ${esc(c.code)})`:""}
          <div class="row">
            <button data-m="cat:${c.id}:-1">⬆️</button>
            <button data-m="cat:${c.id}:1">⬇️</button>
            <button data-del="cat:${c.id}" style="background:#d9534f;color:#fff">O'chirish</button>
          </div>
          ${subCats.filter(sc=>sc.parent==c.id).map(sc=>`
            <div class="row" style="padding-left:16px">
              <span>↳ ${esc(sc.uz)}</span>
              <button data-m="cat:${sc.id}:-1">⬆️</button>
              <button data-m="cat:${sc.id}:1">⬇️</button>
              <button data-del="cat:${sc.id}" style="background:#d9534f;color:#fff">O'chirish</button>
            </div>
          `).join("")}
        </div>
      `).join("")}
    </div>

    <div class="card">
      <h3>🛍️ Mahsulot qo'shish (Rasvetkalar bilan)</h3>
      <input id="p_uz" placeholder="Mahsulot nomi (UZ) *">
      <input id="p_ru" placeholder="Название товара (RU)">
      <input id="p_en" placeholder="Product name (EN)">
      <textarea id="p_tuz" placeholder="Tavsif (UZ)"></textarea>
      <textarea id="p_tru" placeholder="Описание (RU)"></textarea>
      <textarea id="p_ten" placeholder="Description (EN)"></textarea>
      <select id="p_cat">${d.cats.map(c=>`<option value="${c.id}">${c.parent?"↳ ":""}${esc(c.uz)}</option>`).join("")}</select>
      <select id="p_unit"><option value="dona">dona</option><option value="metr">metr</option></select>
      <input id="p_price" inputmode="decimal" placeholder="Asosiy narx (ixtiyoriy)">
      <input id="p_sale" inputmode="decimal" placeholder="Aksiya narxi (ixtiyoriy, asosiy narxdan kichik)">
      <p>Rasmlar (JPG, max 5MB, kamida 1 ta):</p>
      <input type="file" id="p_files" accept="image/jpeg" multiple>
      <div id="p_imgs" class="row">${editImgs.map(id=>`<img class="mini" src="/img/${esc(id)}" alt="">`).join("")}</div>
      <button class="green" id="p_save">Mahsulotni saqlash</button>
      <hr>
      ${d.products.map(p=>`
        <div class="card row">
          <img class="mini" src="/img/${esc(p.images[0]||"")}" alt="">
          <div style="flex:1"><b>${esc(p.uz)}</b> (${p.images.length} rasm, ${esc(p.unit)})<br>${p.price!=null?esc(p.price): "Narx kelishiladi"} ${p.sale!=null?"-> Aksiya: "+esc(p.sale):""}</div>
          <button data-del="product:${p.id}" style="background:#d9534f;color:#fff">O'chirish</button>
        </div>
      `).join("")}
    </div>

    <div class="card">
      <h3>📰 Yangilik qo'shish</h3>
      <input id="n_uz" placeholder="Sarlavha (UZ) *">
      <input id="n_ru" placeholder="Заголовок (RU)">
      <input id="n_en" placeholder="Title (EN)">
      <textarea id="n_tuz" placeholder="Yangilik matni (UZ)"></textarea>
      <textarea id="n_tru" placeholder="Текст новости (RU)"></textarea>
      <textarea id="n_ten" placeholder="News text (EN)"></textarea>
      <input id="n_until" type="date" placeholder="Amal qilish muddati (YYYY-MM-DD)">
      <input type="file" id="n_files" accept="image/jpeg" multiple>
      <button class="green" id="n_save">Yangilikni saqlash</button>
      <hr>
      ${d.news.map(n=>`
        <div class="card row">
          <div style="flex:1"><b>${esc(n.uz)}</b> ${n.until?`(muddat: ${esc(n.until)})`:""}</div>
          <button data-del="news:${n.id}" style="background:#d9534f;color:#fff">O'chirish</button>
        </div>
      `).join("")}
    </div>

    <div class="card">
      <h3>⚙️ Sozlamalar va Biz haqimizda</h3>
      <input id="s_phone" value="${esc(s.phone||"")}" placeholder="Telefon">
      <input id="s_tg" value="${esc(s.tg||"")}" placeholder="Telegram username (masalan: adraschi)">
      <input id="s_ig" value="${esc(s.ig||"")}" placeholder="Instagram username">
      <textarea id="s_ch" placeholder="Kanallar (Nomi|https://... har bir qatorda)">${esc(s.channels||"")}</textarea>
      <input id="s_tags" value="${esc(s.tags||"")}" placeholder="Teglar (#adras #atlas)">
      <textarea id="s_ad_uz" placeholder="Manzil (UZ)">${esc(s.address_uz||"")}</textarea>
      <textarea id="s_dl_uz" placeholder="Yetkazib berish (UZ)">${esc(s.delivery_uz||"")}</textarea>
      <button class="green" id="s_save">Sozlamalarni saqlash</button>
    </div>

    <div class="card">
      <h3>🔑 Parolni o'zgartirish</h3>
      <input id="pw_old" type="password" placeholder="Eski parol">
      <input id="pw_new" type="password" placeholder="Yangi parol (B + kamida 8 ta raqam)">
      <input id="pw_otp" inputmode="numeric" maxlength="6" placeholder="6 xonali OTP kod">
      <button class="yellow" id="pw_save">Parolni yangilash</button>
    </div>

    <div class="card">
      <h3>📩 Oxirgi buyurtmalar logi</h3>
      ${(d.orders||[]).map(o=>`<div class="card"><small>${esc(o.time)} | ${esc(o.via)}</small><pre class="pre">${esc(o.text)}</pre></div>`).join("")||"Buyurtmalar yo'q"}
    </div>
  </div>`;

  $("#alock").onclick=async()=>{
    await api("/api/admin/logout",{},adminToken).catch(()=>{});
    adminToken="";save("atoken","",1);adminUi();
  };
  $("#aexit").onclick=()=>{$("#admin").style.display="none";$("#site").style.display="block";refresh();};
  $("#abackup").onclick=async()=>{
    const blob=await api("/api/admin/backup",{},adminToken);
    const url=URL.createObjectURL(blob);
    const a=document.createElement("a");a.href=url;a.download="adraschi-backup.db";a.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
  $("#c_add").onclick=async()=>{
    try{
      await api("/api/admin/save",{kind:"cat",data:{
        uz:$("#c_uz").value,ru:$("#c_ru").value,en:$("#c_en").value,
        parent:+$("#c_parent").value,code:$("#c_code").value,
        locked:$("#c_locked").checked?1:0,cloud:$("#c_cloud").checked?1:0
      }},adminToken);
      loadAdmin();
    }catch(e){alert(e.message);}
  };

  async function uploadFiles(inputEl){
    const ids=[];
    for(const f of (inputEl.files||[])){
      const b64=await new Promise((res,rej)=>{
        const r=new FileReader();
        r.onload=()=>res(r.result);r.onerror=rej;r.readAsDataURL(f);
      });
      const up=await api("/api/admin/upload",{data:b64},adminToken);
      ids.push(up.id);
    }
    return ids;
  }

  $("#p_files").onchange=async e=>{
    try{
      const added=await uploadFiles(e.target);
      editImgs=[...editImgs,...added];
      $("#p_imgs").innerHTML=editImgs.map(id=>`<img class="mini" src="/img/${esc(id)}" alt="">`).join("");
    }catch(err){alert(err.message);}
  };

  $("#p_save").onclick=async()=>{
    try{
      await api("/api/admin/save",{kind:"product",data:{
        uz:$("#p_uz").value,ru:$("#p_ru").value,en:$("#p_en").value,
        text_uz:$("#p_tuz").value,text_ru:$("#p_tru").value,text_en:$("#p_ten").value,
        cat:+$("#p_cat").value,unit:$("#p_unit").value,
        price:$("#p_price").value||null,sale:$("#p_sale").value||null,
        images:editImgs
      }},adminToken);
      editImgs=[];loadAdmin();
    }catch(e){alert(e.message);}
  };

  $("#n_save").onclick=async()=>{
    try{
      const imgs=await uploadFiles($("#n_files"));
      await api("/api/admin/save",{kind:"news",data:{
        uz:$("#n_uz").value,ru:$("#n_ru").value,en:$("#n_en").value,
        text_uz:$("#n_tuz").value,text_ru:$("#n_tru").value,text_en:$("#n_ten").value,
        until:$("#n_until").value,images:imgs
      }},adminToken);
      loadAdmin();
    }catch(e){alert(e.message);}
  };

  $("#s_save").onclick=async()=>{
    try{
      await api("/api/admin/settings",{data:{
        ...s,
        phone:$("#s_phone").value,tg:$("#s_tg").value,ig:$("#s_ig").value,
        channels:$("#s_ch").value,tags:$("#s_tags").value,
        address_uz:$("#s_ad_uz").value,delivery_uz:$("#s_dl_uz").value
      }},adminToken);
      alert("Saqlandi");loadAdmin();
    }catch(e){alert(e.message);}
  };

  $("#pw_save").onclick=async()=>{
    try{
      await api("/api/admin/password",{old:$("#pw_old").value,new:$("#pw_new").value,otp:$("#pw_otp").value},adminToken);
      alert("Parol yangilandi");adminToken="";save("atoken","",1);adminUi();
    }catch(e){alert(e.message);}
  };

  document.querySelectorAll("#admin [data-m]").forEach(el=>{
    el.onclick=async()=>{
      const [kind,id,dir]=el.dataset.m.split(":");
      await api("/api/admin/move",{kind,id:+id,dir:+dir},adminToken).catch(e=>alert(e.message));
      loadAdmin();
    };
  });

  document.querySelectorAll("#admin [data-del]").forEach(el=>{
    el.onclick=async()=>{
      if(!confirm(t("sure")))return;
      const [kind,id]=el.dataset.del.split(":");
      await api("/api/admin/delete",{kind,id:+id},adminToken).catch(e=>alert(e.message));
      loadAdmin();
    };
  });
}

document.addEventListener("click",e=>{
  const el=e.target.closest("[data-a]");
  if(el&&actions[el.dataset.a])actions[el.dataset.a](el.dataset.id);
});
document.addEventListener("change",e=>{
  if(e.target.id=="lang"){lang=e.target.value;save("lang",lang);render();}
  if(e.target.dataset.a=="cqty"){
    const idx=+e.target.dataset.id, c=cart[idx];
    if(c){c.qty=fix(e.target.value,fresh(c).p.unit);keep();}
  }
});

(async()=>{
  if(!load("seen",0))guide(true);
  else{
    try{await refresh();}catch(e){$("#main").textContent=t("err");}
    if(!load("session",0,1)){save("session",1,1);api("/api/visit").catch(()=>{});}
  }
  const h=document.createElement("button");
  h.textContent="Admin";h.style.fontSize="12px";h.style.padding="5px 8px";
  h.onclick=adminUi;
  document.querySelector("header").appendChild(h);
})();
</script></body></html>
"""

if __name__ == "__main__":
    setup()
    daily_backup()
    server = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
    print("Ishga tushdi: http://127.0.0.1:8080")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nTo'xtatildi.")
