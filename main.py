import os, re, asyncio, logging
from contextlib import asynccontextmanager
import httpx
from fastapi import FastAPI, Request, BackgroundTasks, HTTPException

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")

def ids(name):
    return {int(x) for x in os.getenv(name, "").replace(" ", "").split(",") if x}

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "")
PUBLIC_URL = os.getenv("PUBLIC_URL", "").rstrip("/")
SECRET = os.getenv("WEBHOOK_SECRET", "secret")

http = httpx.AsyncClient(timeout=120)

# ---------------- helpers ----------------
FA = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

def norm(s):
    s = (s or "").translate(FA).replace("ي", "ی").replace("ك", "ک").strip()
    return re.sub(r"[,()*%]", " ", s).strip()

def norm_phone(s):
    d = re.sub(r"\D", "", norm(s))
    if d.startswith("98") and len(d) == 12:
        d = "0" + d[2:]
    elif len(d) == 10 and d.startswith("9"):
        d = "0" + d
    return d

# ---------------- Supabase (PostgREST) ----------------
class DB:
    h = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}",
         "Content-Type": "application/json"}

    async def insert(self, row):
        r = await http.post(f"{SUPABASE_URL}/rest/v1/documents", headers={**self.h, "Prefer": "return=representation"}, json=row)
        r.raise_for_status()
        return r.json()[0]

    async def update(self, doc_id, patch):
        r = await http.patch(f"{SUPABASE_URL}/rest/v1/documents?id=eq.{doc_id}", headers=self.h, json=patch)
        r.raise_for_status()

    async def search(self, q):
        q = norm(q)
        p = norm_phone(q)
        conds = [f"full_name.ilike.*{q}*", f"case_no.ilike.{q}", f"code.ilike.{q}", f"national_id.eq.{q}"]
        if p:
            conds += [f"phone.eq.{p}", f"national_id.eq.{p}"]
        r = await http.get(f"{SUPABASE_URL}/rest/v1/documents",
                           headers=self.h, params={"or": f"({','.join(conds)})", "order": "id.desc", "limit": "20"})
        r.raise_for_status()
        return r.json()

    async def get_session(self, key):
        r = await http.get(f"{SUPABASE_URL}/rest/v1/sessions", headers=self.h, params={"key": f"eq.{key}"})
        r.raise_for_status()
        rows = r.json()
        return rows[0]["data"] if rows else None

    async def set_session(self, key, data):
        if data is None:
            await http.delete(f"{SUPABASE_URL}/rest/v1/sessions?key=eq.{key}", headers=self.h)
            return
        r = await http.post(f"{SUPABASE_URL}/rest/v1/sessions",
                            headers={**self.h, "Prefer": "resolution=merge-duplicates"},
                            json={"key": key, "data": data})
        r.raise_for_status()

db = DB()

# ---------------- Bot API client (Telegram & Bale share the same API shape) ----------------
class Bot:
    def __init__(self, name, token, api, file_api, channel, allowed, fid_col):
        self.name, self.token, self.channel, self.allowed, self.fid_col = name, token, channel, allowed, fid_col
        self.api = f"{api}/bot{token}"
        self.file_api = f"{file_api}/bot{token}"

    async def call(self, method, **data):
        r = await http.post(f"{self.api}/{method}", json=data)
        j = r.json()
        if not j.get("ok"):
            raise RuntimeError(f"{self.name}.{method}: {j}")
        return j["result"]

    async def say(self, chat_id, text):
        return await self.call("sendMessage", chat_id=chat_id, text=text)

    async def download(self, file_id):
        info = await self.call("getFile", file_id=file_id)
        r = await http.get(f"{self.file_api}/{info['file_path']}")
        r.raise_for_status()
        return r.content

    async def send_file(self, chat_id, kind, file, caption="", filename="file"):
        """file: file_id (str) or raw bytes."""
        method, field = ("sendPhoto", "photo") if kind == "photo" else ("sendDocument", "document")
        caption = caption[:1000]
        if isinstance(file, str):
            res = await self.call(method, chat_id=chat_id, **{field: file}, caption=caption)
        else:
            r = await http.post(f"{self.api}/{method}", data={"chat_id": str(chat_id), "caption": caption},
                                files={field: (filename, file)})
            j = r.json()
            if not j.get("ok"):
                raise RuntimeError(f"{self.name}.{method}: {j}")
            res = j["result"]
        return res["photo"][-1]["file_id"] if kind == "photo" else res["document"]["file_id"]

TG = Bot("telegram", os.getenv("TG_BOT_TOKEN", ""), "https://api.telegram.org", "https://api.telegram.org/file",
         os.getenv("TG_ARCHIVE_CHANNEL_ID", ""), ids("TG_ALLOWED_IDS"), "tg_file_id")
BALE = Bot("bale", os.getenv("BALE_BOT_TOKEN", ""), "https://tapi.bale.ai", "https://tapi.bale.ai/file",
           os.getenv("BALE_ARCHIVE_CHANNEL_ID", ""), ids("BALE_ALLOWED_IDS"), "bale_file_id")
OTHER = {TG.name: BALE, BALE.name: TG}

FIELDS = [
    ("full_name", "نام و نام خانوادگی را بفرستید:"),
    ("national_id", "کد ملی را بفرستید:"),
    ("phone", "شماره تلفن را بفرستید:"),
    ("case_no", "شماره پرونده را بفرستید:"),
    ("code", "کد بایگانی (دلخواه) را بفرستید:"),
]
SKIP_NOTE = "\n(برای رد کردن، یک خط تیره - بفرستید. برای لغو: /cancel)"

HELP = ("ربات بایگانی مدارک\n\n"
        "• برای ذخیره مدرک: فایل یا عکس را بفرستید و به سوالات پاسخ دهید.\n"
        "• برای جستجو: کد ملی، شماره تلفن، نام، شماره پرونده یا کد را بفرستید.\n"
        "/cancel لغو عملیات\n/id نمایش آیدی عددی شما")

def caption_of(d):
    return (f"#{d['id']}\nنام: {d.get('full_name') or '-'}\nکد ملی: {d.get('national_id') or '-'}\n"
            f"تلفن: {d.get('phone') or '-'}\nپرونده: {d.get('case_no') or '-'}\nکد: {d.get('code') or '-'}")

def extract_file(msg):
    if msg.get("document"):
        d = msg["document"]
        return {"kind": "document", "file_id": d["file_id"], "file_name": d.get("file_name") or "file"}
    if msg.get("photo"):
        return {"kind": "photo", "file_id": msg["photo"][-1]["file_id"], "file_name": "photo.jpg"}
    return None

# ---------------- core logic ----------------
async def finalize(bot, chat_id, uid, sess):
    f, v = sess["file"], sess["vals"]
    doc = await db.insert({**v, "kind": f["kind"], "file_name": f["file_name"],
                           f"{bot.fid_col}": f["file_id"], "uploaded_by": f"{bot.name}:{uid}"})
    cap = caption_of(doc)
    other = OTHER[bot.name]
    patch, errors = {}, []
    # 1) copy to this platform's archive channel
    try:
        if bot.channel:
            patch[bot.fid_col] = await bot.send_file(bot.channel, f["kind"], f["file_id"], cap)
    except Exception as e:
        errors.append(str(e)); log.exception("own channel")
    # 2) sync to the other platform's channel
    try:
        if other.channel and other.token:
            data = await bot.download(f["file_id"])
            patch[other.fid_col] = await other.send_file(other.channel, f["kind"], data, cap, f["file_name"])
    except Exception as e:
        errors.append(str(e)); log.exception("sync")
    if patch:
        await db.update(doc["id"], patch)
    msg = f"✅ ذخیره شد (شماره #{doc['id']})"
    if errors:
        msg += "\n⚠️ بخشی از همگام‌سازی انجام نشد (لاگ سرور را ببینید)."
    await bot.say(chat_id, msg)

async def send_results(bot, chat_id, docs):
    if not docs:
        await bot.say(chat_id, "موردی پیدا نشد.")
        return
    await bot.say(chat_id, f"{len(docs)} مورد پیدا شد:")
    for d in docs:
        fid = d.get(bot.fid_col)
        try:
            if fid:
                await bot.send_file(chat_id, d["kind"], fid, caption_of(d))
            else:
                other_fid = d.get(OTHER[bot.name].fid_col)
                if other_fid:
                    data = await OTHER[bot.name].download(other_fid)
                    new_fid = await bot.send_file(chat_id, d["kind"], data, caption_of(d), d.get("file_name") or "file")
                    await db.update(d["id"], {bot.fid_col: new_fid})
                else:
                    await bot.say(chat_id, caption_of(d) + "\n(فایل در دسترس نیست)")
        except Exception:
            log.exception("send result")
            await bot.say(chat_id, caption_of(d) + "\n(ارسال فایل ناموفق بود)")

async def handle(bot: Bot, update: dict):
    msg = update.get("message")
    if not msg or msg["chat"].get("type") != "private":
        return
    chat_id, uid = msg["chat"]["id"], msg["from"]["id"]
    text = (msg.get("text") or "").strip()
    key = f"{bot.name}:{uid}"

    if text.startswith("/id"):
        return await bot.say(chat_id, f"آیدی عددی شما: {uid}")
    if uid not in bot.allowed:
        return await bot.say(chat_id, "شما اجازه استفاده از این ربات را ندارید.")
    if text.startswith("/start") or text.startswith("/help"):
        return await bot.say(chat_id, HELP)
    if text.startswith("/cancel"):
        await db.set_session(key, None)
        return await bot.say(chat_id, "لغو شد.")

    sess = await db.get_session(key)
    f = extract_file(msg)

    if f:  # new upload starts
        sess = {"file": f, "step": 0, "vals": {}}
        await db.set_session(key, sess)
        return await bot.say(chat_id, FIELDS[0][1] + SKIP_NOTE)

    if not text:
        return await bot.say(chat_id, "فقط فایل/عکس یا متن بفرستید.")

    if sess and "step" in sess:  # answering questions
        name, _ = FIELDS[sess["step"]]
        if text != "-":
            sess["vals"][name] = norm_phone(text) if name == "phone" else norm(text)
        sess["step"] += 1
        if sess["step"] >= len(FIELDS):
            await db.set_session(key, None)
            if not sess["vals"]:
                return await bot.say(chat_id, "هیچ مشخصه‌ای وارد نشد؛ لغو شد.")
            return await finalize(bot, chat_id, uid, sess)
        await db.set_session(key, sess)
        return await bot.say(chat_id, FIELDS[sess["step"]][1] + SKIP_NOTE)

    await send_results(bot, chat_id, await db.search(text))

# ---------------- web app ----------------
@asynccontextmanager
async def lifespan(app):
    if PUBLIC_URL:
        for bot, path in ((TG, "telegram"), (BALE, "bale")):
            if bot.token:
                try:
                    await bot.call("setWebhook", url=f"{PUBLIC_URL}/webhook/{path}/{SECRET}")
                    log.info("webhook set for %s", path)
                except Exception:
                    log.exception("setWebhook %s", path)
    yield
    await http.aclose()

app = FastAPI(lifespan=lifespan)

@app.get("/health")
async def health():
    return {"ok": True}

async def safe(bot, update):
    try:
        await handle(bot, update)
    except Exception:
        log.exception("handler error")

@app.post("/webhook/{platform}/{secret}")
async def webhook(platform: str, secret: str, request: Request, bg: BackgroundTasks):
    if secret != SECRET or platform not in ("telegram", "bale"):
        raise HTTPException(404)
    bg.add_task(safe, TG if platform == "telegram" else BALE, await request.json())
    return {"ok": True}
