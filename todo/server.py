"""Kleiner Server für die ToDo-App. Nutzt nur die Python-Standardbibliothek."""
import json
import os
import re
import signal
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

DATA = os.environ.get("TODO_DATA", "/data")
PORT = int(os.environ.get("TODO_PORT", "8099"))
# Nur der Ingress-Proxy von Home Assistant darf zugreifen. Er setzt auch die Benutzerkennung.
ALLOWED = set(os.environ.get("TODO_ALLOW", "172.30.32.2").split(","))
WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "index.html")
MAX_BODY = 8 * 1024 * 1024
MAX_ITEM = 64 * 1024
BUSY_FOR = 4 * 3600
ID = re.compile(r"^[\w-]{1,40}$", re.ASCII)
PLACES = [("Küche", "topf", "#FFC83D"), ("Bad", "tropfen", "#7CCBEF"), ("Keller", "treppe", "#A3ADFF"),
          ("Büro", "monitor", "#4CC9AD"), ("Draußen", "baum", "#A9D356"), ("Unterwegs", "pin", "#F7A3C6")]

lock = threading.Lock()


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def connect():
    os.makedirs(DATA, exist_ok=True)
    con = sqlite3.connect(os.path.join(DATA, "todo.db"), check_same_thread=False, isolation_level=None)
    con.execute("PRAGMA synchronous=FULL")
    con.executescript("""
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, val INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS todos(id TEXT PRIMARY KEY, owner TEXT NOT NULL, shared INTEGER NOT NULL, ver INTEGER NOT NULL, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS places(id TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS prefs(user TEXT NOT NULL, key TEXT NOT NULL, val TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(user, key));
    """)
    if not con.execute("SELECT 1 FROM meta WHERE key='rev'").fetchone():
        con.execute("BEGIN")
        for i, (name, icon, color) in enumerate(PLACES, 1):
            con.execute("INSERT INTO places VALUES(?,?)", (f"p{i}", dump({"name": name, "icon": icon, "color": color})))
        con.execute("INSERT INTO meta VALUES('rev',1)")
        con.execute("COMMIT")
    return con


db = None


def bump():
    db.execute("UPDATE meta SET val=val+1 WHERE key='rev'")


def revision():
    return db.execute("SELECT val FROM meta WHERE key='rev'").fetchone()[0]


def state(user):
    names = dict(db.execute("SELECT id,name FROM users"))
    todos, visible = [], set()
    for tid, owner, shared, ver, data in db.execute("SELECT * FROM todos WHERE owner=? OR shared=1 ORDER BY rowid", (user,)):
        todos.append({**json.loads(data), "id": tid, "owner": owner, "shared": bool(shared), "ver": ver})
        if shared:
            visible.add(tid)
    prefs = {k: json.loads(v) for k, v in db.execute("SELECT key,val FROM prefs WHERE user=?", (user,))}
    # Welche gemeinsamen ToDos hat gerade jemand anderes im Fokus?
    busy = {}
    for uid, val in db.execute("SELECT user,val FROM prefs WHERE key='focus' AND user<>? AND at>?", (user, time.time() - BUSY_FOR)):
        focus = json.loads(val)
        if focus and focus.get("id") in visible:
            busy[focus["id"]] = uid
    return {"v": 1, "rev": revision(), "me": user, "users": names, "busy": busy, "todos": todos,
            "places": [{**json.loads(d), "id": i} for i, d in db.execute("SELECT id,data FROM places ORDER BY rowid")],
            "set": prefs.get("set"), "hide": prefs.get("hide"), "focus": prefs.get("focus")}


def put_todo(user, todo, ver):
    """Speichert ein ToDo. False heißt: inzwischen von anderer Stelle geändert."""
    tid = todo.get("id")
    if not isinstance(tid, str) or not ID.match(tid) or not isinstance(todo.get("title"), str):
        return False
    shared = bool(todo.get("shared"))
    data = dump({k: v for k, v in todo.items() if k not in ("id", "owner", "shared", "ver")})
    if len(data) > MAX_ITEM:
        return False
    row = db.execute("SELECT owner,shared,ver,data FROM todos WHERE id=?", (tid,)).fetchone()
    if row is None:
        if ver:
            return False
        owner = todo.get("owner")
        known = isinstance(owner, str) and db.execute("SELECT 1 FROM users WHERE id=?", (owner,)).fetchone()
        db.execute("INSERT INTO todos VALUES(?,?,?,1,?)", (tid, owner if shared and known else user, shared, data))
        return True
    owner, was_shared, cur, old = row
    if owner != user and not was_shared:
        return False
    if owner != user:
        shared = True  # Nur wer es angelegt hat, darf es wieder privat machen
    if data == old and shared == bool(was_shared):
        return True
    if ver != cur:
        return False
    db.execute("UPDATE todos SET shared=?,ver=ver+1,data=? WHERE id=?", (shared, data, tid))
    return True


def del_todo(user, tid, ver):
    row = db.execute("SELECT owner,shared,ver FROM todos WHERE id=?", (tid,)).fetchone()
    if row is None:
        return True
    if (row[0] != user and not row[1]) or row[2] != ver:
        return False
    db.execute("DELETE FROM todos WHERE id=?", (tid,))
    return True


def apply(user, op):
    kind = op.get("op")
    if kind == "put":
        return put_todo(user, op["todo"], op.get("ver") or 0)
    if kind == "del":
        return del_todo(user, op["id"], op.get("ver"))
    if kind == "place":
        place = op["place"]
        if not isinstance(place.get("id"), str) or not ID.match(place["id"]) or not isinstance(place.get("name"), str):
            return False
        data = dump({k: str(place.get(k, ""))[:60] for k in ("name", "icon", "color")})
        db.execute("INSERT INTO places VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data", (place["id"], data))
        return True
    if kind == "delplace":
        db.execute("DELETE FROM places WHERE id=?", (op["id"],))
        return True
    if kind in ("set", "hide", "focus"):
        val = op.get("val")
        if val is not None and not isinstance(val, dict):
            return False
        db.execute("INSERT OR REPLACE INTO prefs VALUES(?,?,?,?)", (user, kind, dump(val), time.time()))
        return True
    return False


def sync(user, ops):
    lost = []
    db.execute("BEGIN")
    try:
        for op in ops:
            db.execute("SAVEPOINT op")
            try:
                ok = apply(user, op)
            except (KeyError, TypeError, AttributeError, ValueError, sqlite3.InterfaceError, sqlite3.ProgrammingError):
                ok = False
                db.execute("ROLLBACK TO op")
            db.execute("RELEASE op")
            if not ok:
                todo = op.get("todo") if isinstance(op, dict) else None
                lost.append(str(todo.get("title", ""))[:80] if isinstance(todo, dict) else "")
        if ops:
            bump()
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return {**state(user), "lost": lost}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ToDo"
    sys_version = ""
    timeout = 60

    def log_message(self, *args):
        pass

    def reply(self, code, body, kind="application/json; charset=utf-8", extra=()):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if code >= 400:
            self.send_header("Connection", "close")
            self.close_connection = True
        for key, val in extra:
            self.send_header(key, val)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def user(self):
        """Prüft den Absender und merkt sich den Namen. None heißt: Antwort ist schon raus."""
        if "*" not in ALLOWED and self.client_address[0] not in ALLOWED:
            self.reply(403, {"error": "Nur über Home Assistant erreichbar"})
            return None

        def head(key):
            raw = self.headers.get(key) or ""
            try:
                return raw.encode("latin-1").decode("utf-8").strip()
            except UnicodeError:
                return raw.strip()
        uid = head("X-Remote-User-Id")
        if not ID.match(uid):
            self.reply(401, {"error": "Home Assistant hat kein Konto übermittelt. Bitte Home Assistant aktualisieren."})
            return None
        name = (head("X-Remote-User-Display-Name") or head("X-Remote-User-Name") or "Unbekannt")[:60]
        with lock:
            row = db.execute("SELECT name FROM users WHERE id=?", (uid,)).fetchone()
            if not row or row[0] != name:
                db.execute("INSERT OR REPLACE INTO users VALUES(?,?)", (uid, name))
                bump()
        return uid

    def do_GET(self):
        url = urlsplit(self.path)
        user = self.user()
        if user is None:
            return
        if url.path == "/":
            with open(WEB, "rb") as f:
                body = f.read()
            csp = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; font-src data:; "
                   "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'")
            self.reply(200, body, "text/html; charset=utf-8", [("Content-Security-Policy", csp)])
        elif url.path == "/api/state":
            known = parse_qs(url.query).get("rev", [""])[0]
            with lock:
                body = {"same": True} if known == str(revision()) else state(user)
            self.reply(200, body)
        elif url.path == "/api/backup":
            with lock:
                body = state(user)
            for key in ("rev", "busy", "users", "me", "focus"):
                body.pop(key)
            name = time.strftime("todo-backup-%Y-%m-%d.json")
            self.reply(200, body, extra=[("Content-Disposition", f'attachment; filename="{name}"')])
        else:
            self.reply(404, {"error": "Nicht gefunden"})

    do_HEAD = do_GET

    def do_POST(self):
        user = self.user()
        if user is None:
            return
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self.reply(411, {"error": "Länge fehlt"})
        # JSON als Pflicht verhindert, dass fremde Webseiten heimlich Formulare absenden
        if urlsplit(self.path).path != "/api/sync" or "application/json" not in self.headers.get("Content-Type", ""):
            return self.reply(404, {"error": "Nicht gefunden"})
        if not 0 <= size <= MAX_BODY:
            return self.reply(413, {"error": "Zu groß"})
        try:
            ops = json.loads(self.rfile.read(size))["ops"]
            if not isinstance(ops, list) or not all(isinstance(o, dict) for o in ops):
                raise ValueError
        except (ValueError, KeyError, TypeError, RecursionError):
            return self.reply(400, {"error": "Ungültige Daten"})
        with lock:
            body = sync(user, ops)
        self.reply(200, body)


def main():
    global db
    db = connect()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    print(f"ToDo läuft auf Port {PORT}", flush=True)
    server.serve_forever()
    with lock:
        db.close()
    print("ToDo beendet", flush=True)


if __name__ == "__main__":
    sys.exit(main())
