#!/usr/bin/env python3
"""UTRONIX Mini App API — safe starter. Real-money game settlement is intentionally disabled."""
import os, json, sqlite3, hmac, hashlib, urllib.parse, time
from dotenv import load_dotenv
load_dotenv()
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

ROOT=Path(__file__).resolve().parent
DB_PATH=ROOT/"utronix.sqlite3"
BOT_TOKEN=os.getenv("BOT_TOKEN","").strip()
ADMIN_IDS={x.strip() for x in os.getenv("ADMIN_IDS","").split(",") if x.strip()}
HOST=os.getenv("HOST","127.0.0.1")
PORT=int(os.getenv("PORT","5174"))
DEMO_AUTH=os.getenv("DEMO_AUTH","1")=="1"

def db():
    c=sqlite3.connect(DB_PATH, timeout=15)
    c.row_factory=sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("""CREATE TABLE IF NOT EXISTS wallet_requests(
      id INTEGER PRIMARY KEY AUTOINCREMENT, telegram_id TEXT NOT NULL,
      kind TEXT NOT NULL CHECK(kind IN ('deposit','withdraw')),
      amount REAL NOT NULL CHECK(amount>0), details TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'pending', created_at INTEGER NOT NULL,
      reviewed_at INTEGER, reviewed_by TEXT, admin_note TEXT DEFAULT '')""")
    c.execute("""CREATE TABLE IF NOT EXISTS audit_log(
      id INTEGER PRIMARY KEY AUTOINCREMENT, admin_id TEXT NOT NULL,
      request_id INTEGER NOT NULL, action TEXT NOT NULL, note TEXT DEFAULT '',
      created_at INTEGER NOT NULL)""")
    c.commit()
    return c

def telegram_user(init_data):
    if not init_data:
        if DEMO_AUTH:
            return {"id":"0","first_name":"Demo","username":"demo","is_admin":False}
        raise ValueError("telegram_auth_required")
    if not BOT_TOKEN:
        raise ValueError("bot_token_not_configured")
    data=dict(urllib.parse.parse_qsl(init_data,keep_blank_values=True))
    received=data.pop("hash",None)
    if not received: raise ValueError("invalid_telegram_hash")
    check="\n".join(f"{k}={v}" for k,v in sorted(data.items()))
    secret=hmac.new(b"WebAppData",BOT_TOKEN.encode(),hashlib.sha256).digest()
    expected=hmac.new(secret,check.encode(),hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected,received): raise ValueError("invalid_telegram_signature")
    auth_date=int(data.get("auth_date","0"))
    if auth_date< int(time.time())-86400: raise ValueError("telegram_auth_expired")
    user=json.loads(data.get("user","{}"))
    if not user.get("id"): raise ValueError("telegram_user_missing")
    uid=str(user["id"])
    return {**user,"id":uid,"is_admin":uid in ADMIN_IDS}

class Handler(SimpleHTTPRequestHandler):
    def __init__(self,*a,**kw): super().__init__(*a,directory=str(ROOT/"web"),**kw)
    def log_message(self,fmt,*args):
        if os.getenv("LOG_HTTP","0")=="1": super().log_message(fmt,*args)
    def send_json(self,status,obj):
        raw=json.dumps(obj,ensure_ascii=False).encode()
        self.send_response(status);self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Content-Length",str(len(raw)));self.send_header("Cache-Control","no-store")
        self.end_headers();self.wfile.write(raw)
    def body(self):
        n=int(self.headers.get("Content-Length","0"))
        if n<0 or n>20000: raise ValueError("invalid_body_size")
        return json.loads(self.rfile.read(n) or b"{}")
    def user(self):
        return telegram_user(self.headers.get("X-Telegram-Init-Data",""))
    def do_GET(self):
        if self.path=="/api/health": return self.send_json(200,{"ok":True,"service":"UTRONIX","mode":"demo"})
        if self.path=="/api/me":
            try:
                u=self.user()
                return self.send_json(200,{"ok":True,"user":{k:u.get(k) for k in ("id","first_name","username","is_admin")}})
            except Exception as e: return self.send_json(401,{"ok":False,"error":str(e)})
        if self.path=="/api/wallet/requests":
            try:
                u=self.user(); c=db()
                rows=c.execute("SELECT id,kind,amount,details,status,created_at FROM wallet_requests WHERE telegram_id=? ORDER BY id DESC LIMIT 50",(u["id"],)).fetchall()
                c.close();return self.send_json(200,{"ok":True,"items":[dict(x) for x in rows]})
            except Exception as e:return self.send_json(401,{"ok":False,"error":str(e)})
        if self.path=="/api/admin/requests":
            try:
                u=self.user()
                if not u["is_admin"]: return self.send_json(403,{"ok":False,"error":"admin_only"})
                c=db();rows=c.execute("SELECT * FROM wallet_requests ORDER BY id DESC LIMIT 200").fetchall();c.close()
                return self.send_json(200,{"ok":True,"items":[dict(x) for x in rows]})
            except Exception as e:return self.send_json(401,{"ok":False,"error":str(e)})
        return super().do_GET()
    def do_POST(self):
        try:
            u=self.user(); data=self.body()
            if self.path=="/api/wallet/request":
                kind=data.get("kind"); amount=float(data.get("amount",0)); details=str(data.get("details",""))[:1500]
                if kind not in ("deposit","withdraw") or not (0<amount<=100000): return self.send_json(400,{"ok":False,"error":"invalid_request"})
                c=db();cur=c.execute("INSERT INTO wallet_requests(telegram_id,kind,amount,details,created_at) VALUES(?,?,?,?,?)",(u["id"],kind,amount,details,int(time.time())))
                rid=cur.lastrowid;c.commit();c.close()
                return self.send_json(201,{"ok":True,"id":rid,"status":"pending","notice":"Заявка записана. В этой версии реальные переводы и зачисления отключены."})
            if self.path.startswith("/api/admin/request/"):
                if not u["is_admin"]: return self.send_json(403,{"ok":False,"error":"admin_only"})
                rid=int(self.path.rsplit("/",1)[1]); action=data.get("action"); note=str(data.get("note",""))[:500]
                if action not in ("reviewed","rejected","completed"): return self.send_json(400,{"ok":False,"error":"invalid_action"})
                c=db();row=c.execute("SELECT id,status FROM wallet_requests WHERE id=?",(rid,)).fetchone()
                if not row: c.close();return self.send_json(404,{"ok":False,"error":"not_found"})
                if row["status"]!="pending": c.close();return self.send_json(409,{"ok":False,"error":"already_processed"})
                c.execute("UPDATE wallet_requests SET status=?,reviewed_at=?,reviewed_by=?,admin_note=? WHERE id=? AND status='pending'",(action,int(time.time()),u["id"],note,rid))
                c.execute("INSERT INTO audit_log(admin_id,request_id,action,note,created_at) VALUES(?,?,?,?,?)",(u["id"],rid,action,note,int(time.time())))
                c.commit();c.close()
                return self.send_json(200,{"ok":True,"status":action,"note":"Статус сохранён. Перевод TON не выполнялся."})
            return self.send_json(404,{"ok":False,"error":"not_found"})
        except ValueError as e:return self.send_json(400,{"ok":False,"error":str(e)})
        except Exception as e:return self.send_json(500,{"ok":False,"error":"server_error","detail":str(e)[:200]})

if __name__=="__main__":
    db().close()
    print(f"UTRONIX API listening on http://{HOST}:{PORT}")
    print("DEMO MODE: real-money betting, crediting and transfers are disabled.")
    ThreadingHTTPServer((HOST,PORT),Handler).serve_forever()
