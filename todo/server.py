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
HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web", "index.html")
SCHEMA = 2  # Aufbau der Datenbank
API = "2"  # Muss zur Oberfläche passen. Alte, noch offene Seiten dürfen nichts mehr speichern.
MAX_BODY = 8 * 1024 * 1024
MAX_ITEM = 64 * 1024
BUSY_FOR = 4 * 3600
KEEP_BACKUPS = 5
ID = re.compile(r"^[\w-]{1,40}$", re.ASCII)
COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
ICON = re.compile(r"^([a-z0-9]{1,20}|t:.{1,3}|m:[MmLlHhVvCcSsQqTtAaZz0-9 ,.\-eE+]{1,2600})$")
# id, Name, Symbol, Farbe, Bereich
PLACES = [
    ("og", "OG", "t:OG", "#FFC83D", None), ("og-kueche", "Küche", "topf", "", "og"), ("og-wc", "Gäste-WC", "wc", "", "og"),
    ("og-terrasse", "Terrasse", "sonne", "", "og"),
    ("ug", "UG", "t:UG", "#7CCBEF", None), ("ug-bad", "Bad", "tropfen", "", "ug"), ("ug-buero", "Büro", "tisch", "", "ug"),
    ("ug-schlafzimmer", "Schlafzimmer", "bett", "", "ug"), ("ug-wohnzimmer", "Wohnzimmer", "sofa", "", "ug"),
    ("draussen", "Draußen", "baum", "#A9D356", None), ("draussen-auto", "Auto", "auto", "", "draussen"),
    ("pc", "Am PC", "monitor", "#A3ADFF", None), ("personen", "Für Personen", "person", "#F7A3C6", None)]
# Häufige deutsche Suchwörter, die Symbolnamen sind englisch
GERMAN = {
    "küche": "stove pot kitchen fridge", "herd": "stove", "kochen": "pot chef", "kühlschrank": "fridge", "bad": "shower bathtub toilet", "dusche": "shower",
    "wanne": "bathtub", "wc": "toilet", "klo": "toilet", "toilette": "toilet", "wasser": "water faucet", "schlaf": "bed sleep", "bett": "bed",
    "wohnzimmer": "sofa television", "sofa": "sofa", "couch": "sofa", "sessel": "seat", "fernseher": "television", "büro": "desk briefcase", "schreibtisch": "desk",
    "arbeit": "briefcase", "uni": "school", "schule": "school", "auto": "car", "garage": "garage", "carport": "garage car", "fahrrad": "bicycle bike", "rad": "bicycle",
    "bahn": "train", "bus": "bus", "garten": "flower tree shovel", "pflanze": "flower sprout leaf", "blume": "flower", "baum": "tree", "terrasse": "balcony umbrella grill",
    "balkon": "balcony", "grill": "grill", "sonne": "weather-sunny", "draußen": "tree walk pine", "keller": "stairs-down", "treppe": "stairs", "dach": "home-roof",
    "haus": "home house", "zuhause": "home", "wohnung": "home apartment", "tür": "door", "fenster": "window", "flur": "door coat-rack hanger", "kinder": "baby teddy-bear",
    "person": "account", "personen": "account-group", "freund": "account-heart", "familie": "human-male-female-child", "geschenk": "gift", "herz": "heart",
    "einkauf": "cart basket", "einkaufen": "cart basket", "laden": "store", "supermarkt": "cart store", "baumarkt": "hammer hard-hat", "post": "email mailbox package",
    "brief": "email mailbox", "paket": "package", "werkzeug": "hammer wrench tools", "werkstatt": "hammer tools", "hammer": "hammer", "computer": "laptop desktop monitor",
    "pc": "desktop monitor laptop", "laptop": "laptop", "handy": "cellphone", "telefon": "phone", "drucker": "printer", "3d-druck": "printer-3d", "wäsche": "washing-machine hanger tshirt",
    "waschmaschine": "washing-machine", "trockner": "tumble-dryer", "putzen": "broom spray vacuum", "müll": "trash delete recycle", "tier": "paw", "hund": "dog", "katze": "cat",
    "sport": "dumbbell run", "musik": "music", "buch": "book", "lesen": "book", "geld": "cash piggy-bank", "bank": "bank", "arzt": "stethoscope hospital", "medizin": "pill medical",
    "kaffee": "coffee", "essen": "food silverware", "licht": "lightbulb lamp", "lampe": "lamp ceiling-light", "strom": "flash power-plug", "heizung": "radiator", "schlüssel": "key",
    "schrank": "wardrobe cupboard dresser", "regal": "bookshelf", "kiste": "archive package", "lager": "warehouse archive", "kamera": "camera", "foto": "camera image", "reise": "airplane bag-suitcase",
    "urlaub": "palm-tree beach", "kalender": "calendar", "stern": "star", "spiel": "gamepad controller", "hobby": "palette puzzle"}

lock = threading.Lock()
db = None
icons = None


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# ---------- Datenbank anlegen und umstellen ----------

def backup(con, path, label):
    """Vollständige Kopie der Datenbank, bevor etwas umgestellt wird."""
    folder = os.path.join(DATA, "backups")
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, f"todo-{time.strftime('%Y%m%d-%H%M%S')}-{label}.db")
    copy = sqlite3.connect(target + ".tmp")
    con.backup(copy)
    ok = copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    copy.close()
    if not ok:
        raise SystemExit("Sicherung der Datenbank fehlgeschlagen. Es wurde nichts verändert.")
    os.replace(target + ".tmp", target)
    for old in sorted(f for f in os.listdir(folder) if f.endswith(".db"))[:-KEEP_BACKUPS]:
        os.remove(os.path.join(folder, old))
    print(f"Sicherung angelegt: {os.path.basename(target)}", flush=True)


def seed_places(con):
    for pid, name, icon, color, parent in PLACES:
        data = {"name": name, "icon": icon, "color": color or "#CFCFCB", "parent": parent, "ask": pid == "personen", "old": False}
        con.execute("INSERT INTO places VALUES(?,?)", (pid, dump(data)))


def upgrade_1_to_2(con):
    """Prioritäten statt Stern, 60 und 60+ getrennt, Bereiche mit Räumen, Vorschläge, Zugriff."""
    con.execute("ALTER TABLE todos ADD COLUMN to_user TEXT")
    con.execute("CREATE TABLE conf(key TEXT PRIMARY KEY, val TEXT NOT NULL)")
    for tid, raw in con.execute("SELECT id,data FROM todos").fetchall():
        todo = json.loads(raw)
        todo["prio"] = 2 if todo.pop("imp", False) else 1
        # Bisher hieß die längste Stufe "60+", die gibt es weiterhin, jetzt als eigener Wert
        for part in [todo, *(todo.get("steps") or [])]:
            if part.get("dur") == 60:
                part["dur"] = 99
        con.execute("UPDATE todos SET data=?,ver=ver+1 WHERE id=?", (dump(todo), tid))
    for pid, raw in con.execute("SELECT id,data FROM places").fetchall():
        con.execute("UPDATE places SET data=? WHERE id=?", (dump({**json.loads(raw), "parent": None, "ask": False, "old": True}), pid))
    seed_places(con)
    for user, raw in con.execute("SELECT user,val FROM prefs WHERE key='set'").fetchall():
        val = json.loads(raw) or {}
        if val.get("time") == 60:
            val["time"] = 99
        con.execute("UPDATE prefs SET val=? WHERE user=? AND key='set'", (dump(val), user))
    con.execute("UPDATE meta SET val=val+1 WHERE key='rev'")


def connect():
    os.makedirs(DATA, exist_ok=True)
    path = os.path.join(DATA, "todo.db")
    con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    con.execute("PRAGMA synchronous=FULL")
    known = con.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone()
    schema = con.execute("PRAGMA user_version").fetchone()[0] or (1 if known else 0)
    if schema > SCHEMA:
        raise SystemExit("Die Datenbank stammt aus einer neueren Version der App. Bitte die App aktualisieren.")
    if schema and schema < SCHEMA:
        backup(con, path, f"v{schema}")
    con.execute("BEGIN IMMEDIATE")
    try:
        if not schema:
            con.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, val INTEGER NOT NULL)")
            con.execute("CREATE TABLE users(id TEXT PRIMARY KEY, name TEXT NOT NULL)")
            con.execute("CREATE TABLE todos(id TEXT PRIMARY KEY, owner TEXT NOT NULL, shared INTEGER NOT NULL, ver INTEGER NOT NULL, data TEXT NOT NULL, to_user TEXT)")
            con.execute("CREATE TABLE places(id TEXT PRIMARY KEY, data TEXT NOT NULL)")
            con.execute("CREATE TABLE prefs(user TEXT NOT NULL, key TEXT NOT NULL, val TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(user, key))")
            con.execute("CREATE TABLE conf(key TEXT PRIMARY KEY, val TEXT NOT NULL)")
            con.execute("INSERT INTO meta VALUES('rev',1)")
            seed_places(con)
        elif schema == 1:
            upgrade_1_to_2(con)
        con.execute(f"PRAGMA user_version={SCHEMA}")
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    if schema and schema < SCHEMA:
        print(f"Datenbank von Version {schema} auf {SCHEMA} umgestellt", flush=True)
    try:
        with open(os.path.join(DATA, "options.json"), encoding="utf-8") as f:
            if json.load(f).get("zugriff_zuruecksetzen"):
                con.execute("DELETE FROM conf WHERE key='members'")
                con.execute("UPDATE meta SET val=val+1 WHERE key='rev'")
                print("Zugriff zurückgesetzt. Bitte die Option wieder ausschalten.", flush=True)
    except (OSError, ValueError, AttributeError):
        pass
    return con


# ---------- Lesen ----------

def bump():
    db.execute("UPDATE meta SET val=val+1 WHERE key='rev'")


def revision():
    return db.execute("SELECT val FROM meta WHERE key='rev'").fetchone()[0]


def members():
    row = db.execute("SELECT val FROM conf WHERE key='members'").fetchone()
    return json.loads(row[0]) if row else None


def state(user):
    todos, visible = [], set()
    for tid, owner, shared, ver, data in db.execute(
            "SELECT id,owner,shared,ver,data FROM todos WHERE owner=? OR shared=1 OR to_user=? ORDER BY rowid", (user, user)):
        todos.append({**json.loads(data), "id": tid, "owner": owner, "shared": bool(shared), "ver": ver})
        if shared:
            visible.add(tid)
    prefs = {k: json.loads(v) for k, v in db.execute("SELECT key,val FROM prefs WHERE user=?", (user,))}
    # Welche gemeinsamen ToDos hat gerade jemand anderes im Fokus oder in seinem Ablauf?
    busy, allowed = {}, members()
    for uid, val in db.execute("SELECT user,val FROM prefs WHERE key='focus' AND user<>? AND at>?", (user, time.time() - BUSY_FOR)):
        focus = json.loads(val)
        if not focus or (allowed and uid not in allowed):
            continue
        queue = focus.get("q") if isinstance(focus.get("q"), list) else []
        start = focus.get("i") if isinstance(focus.get("i"), int) else 0
        for tid in [focus.get("id"), *queue[max(0, start):]]:
            if isinstance(tid, str) and tid in visible:
                busy[tid] = uid
    places = [{**json.loads(d), "id": i} for i, d in db.execute("SELECT id,data FROM places ORDER BY rowid")]
    old = {p["id"]: 0 for p in places if p.get("old")}
    if old:
        for (raw,) in db.execute("SELECT data FROM todos"):
            todo = json.loads(raw)
            if todo.get("done"):
                continue
            for pid in {todo.get("place"), *(s.get("place") for s in todo.get("steps") or [])}:
                if pid in old:
                    old[pid] += 1
    return {"v": 2, "api": API, "rev": revision(), "me": user, "users": dict(db.execute("SELECT id,name FROM users")), "members": allowed, "busy": busy,
            "old": old, "todos": todos, "places": places, "set": prefs.get("set"), "hide": prefs.get("hide"), "focus": prefs.get("focus")}


# ---------- Schreiben ----------

def put_todo(user, todo, ver):
    """Speichert ein ToDo. False heißt: nicht erlaubt oder inzwischen von anderer Stelle geändert."""
    tid = todo.get("id")
    if not isinstance(tid, str) or not ID.match(tid) or not isinstance(todo.get("title"), str):
        return False
    todo = {k: v for k, v in todo.items() if k not in ("id", "ver")}
    owner, shared = todo.pop("owner", None), bool(todo.pop("shared", False))

    def known(uid):
        return isinstance(uid, str) and db.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone()
    row = db.execute("SELECT owner,shared,ver,data,to_user FROM todos WHERE id=?", (tid,)).fetchone()
    if row is None:
        if ver:
            return False
        owner = owner if shared and known(owner) else user
    elif row[0] == user:
        owner = user
    elif row[1]:  # Gemeinsam: Nur wer es angelegt hat, darf es wieder privat machen oder zuweisen
        owner, shared, todo["to"] = row[0], True, None
    elif row[4] == user:  # Vorschlag: annehmen, ablehnen, erledigen
        owner, shared, todo["to"] = row[0], False, user
        if todo.get("offer") not in ("open", "yes", "no"):
            return False
    else:
        return False
    if shared or not todo.get("to") or todo["to"] == owner or not known(todo["to"]):
        todo["to"] = todo["offer"] = None
    elif todo.get("offer") not in ("open", "yes", "no"):
        todo["offer"] = "open"
    to_user = todo["to"] if todo["offer"] in ("open", "yes") else None
    data = dump(todo)
    if len(data) > MAX_ITEM:
        return False
    if row is None:
        db.execute("INSERT INTO todos(id,owner,shared,ver,data,to_user) VALUES(?,?,?,1,?,?)", (tid, owner, shared, data, to_user))
        return True
    if data == row[3] and shared == bool(row[1]):
        return True
    if ver != row[2]:
        return False
    db.execute("UPDATE todos SET shared=?,ver=ver+1,data=?,to_user=? WHERE id=?", (shared, data, to_user, tid))
    return True


def del_todo(user, tid, ver):
    row = db.execute("SELECT owner,shared,ver FROM todos WHERE id=?", (tid,)).fetchone()
    if row is None:
        return True
    if (row[0] != user and not row[1]) or row[2] != ver:
        return False
    db.execute("DELETE FROM todos WHERE id=?", (tid,))
    return True


def remap(mapping):
    """Hängt alle ToDos um, auch die privaten der anderen Person, damit nichts ins Leere zeigt."""
    for tid, raw in db.execute("SELECT id,data FROM todos").fetchall():
        todo = json.loads(raw)
        for part in [todo, *(todo.get("steps") or [])]:
            if part.get("place") in mapping:
                part["place"] = mapping[part["place"]]
        data = dump(todo)
        if data != raw:
            db.execute("UPDATE todos SET data=?,ver=ver+1 WHERE id=?", (data, tid))


def place_of(pid):
    row = db.execute("SELECT data FROM places WHERE id=?", (pid,)).fetchone() if isinstance(pid, str) else None
    return json.loads(row[0]) if row else None


def put_place(place):
    pid, name = place.get("id"), place.get("name")
    if not isinstance(pid, str) or not ID.match(pid) or not isinstance(name, str) or not name.strip():
        return False
    if not ICON.match(str(place.get("icon"))) or not COLOR.match(str(place.get("color"))):
        return False
    parent = place.get("parent")
    if parent is not None:
        top = place_of(parent)
        if not top or top.get("parent") or parent == pid:
            return False
    data = {"name": name[:40], "icon": place["icon"], "color": place["color"], "parent": parent, "ask": bool(place.get("ask")), "old": bool(place.get("old"))}
    db.execute("INSERT INTO places VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data", (pid, dump(data)))
    return True


def del_place(pid):
    place = place_of(pid)
    if not place:
        return True
    gone = {pid: place.get("parent")}
    for rid, raw in db.execute("SELECT id,data FROM places").fetchall():
        if json.loads(raw).get("parent") == pid:
            gone[rid] = None
    remap(gone)
    db.executemany("DELETE FROM places WHERE id=?", [(i,) for i in gone])
    return True


def move_old(mapping):
    """Umzug nach dem Update: alte Orte auf neue Bereiche und Räume legen."""
    clean = {}
    for old, new in mapping.items():
        place = place_of(old)
        if place and place.get("old"):
            target = place_of(new) if new else None
            clean[old] = new if target and not target.get("old") else None
    remap(clean)
    db.executemany("DELETE FROM places WHERE id=?", [(i,) for i in clean])
    return True


def set_members(user, ids):
    if not isinstance(ids, list) or user not in ids or not 1 <= len(set(ids)) <= 2:
        return False
    if any(not isinstance(i, str) or not db.execute("SELECT 1 FROM users WHERE id=?", (i,)).fetchone() for i in ids):
        return False
    db.execute("INSERT OR REPLACE INTO conf VALUES('members',?)", (dump(sorted(set(ids))),))
    return True


def apply(user, op):
    kind = op.get("op")
    if kind == "put":
        return put_todo(user, op["todo"], op.get("ver") or 0)
    if kind == "del":
        return del_todo(user, op["id"], op.get("ver"))
    if kind == "place":
        return put_place(op["place"])
    if kind == "delplace":
        return del_place(op["id"])
    if kind == "move":
        return move_old(op["map"])
    if kind == "members":
        return set_members(user, op["ids"])
    if kind in ("set", "hide", "focus"):
        val = op.get("val")
        if val is not None and not isinstance(val, dict):
            return False
        data = dump(val)
        if len(data) > MAX_ITEM:
            return False
        db.execute("INSERT OR REPLACE INTO prefs VALUES(?,?,?,?)", (user, kind, data, time.time()))
        return True
    return False


def sync(user, ops):
    lost = []
    db.execute("BEGIN IMMEDIATE")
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
                todo = op.get("todo")
                lost.append(str(todo.get("title", ""))[:80] if isinstance(todo, dict) else "")
        if ops:
            bump()
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return {**state(user), "lost": lost}


# ---------- Symbole ----------

def find_icons(query):
    global icons
    if icons is None:
        with open(os.path.join(HERE, "icons.json"), encoding="utf-8") as f:
            icons = json.load(f)
    query = query.strip().lower()[:40]
    if len(query) < 2:
        return []
    words = {query.replace(" ", "-")}
    for german, english in GERMAN.items():
        if german.startswith(query) or (len(german) > 2 and query.startswith(german)):
            words.update(english.split())
    hits = []
    for name, path, extra in icons:
        parts, best = name.split("-"), 0
        for word in words:
            if name in (word, word + "-outline"):
                best = max(best, 5)
            elif name.startswith(word + "-"):
                best = max(best, 4)
            elif word in parts:
                best = max(best, 3)
            elif any(p.startswith(word) for p in parts):
                best = max(best, 2)
            elif len(word) > 3 and word in extra:
                best = max(best, 1)
        if best:
            hits.append((-best, "outline" not in parts, len(name), name, path))
    hits.sort()
    return [{"n": h[3], "p": h[4]} for h in hits[:60]]


# ---------- HTTP ----------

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

    def user(self, api=True):
        """Prüft Absender und Zugriff und merkt sich den Namen. None heißt: Antwort ist schon raus."""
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
            self.reply(401, {"code": "account", "error": "Home Assistant hat kein Konto übermittelt. Bitte Home Assistant aktualisieren."})
            return None
        name = (head("X-Remote-User-Display-Name") or head("X-Remote-User-Name") or "Unbekannt")[:60]
        with lock:
            row = db.execute("SELECT name FROM users WHERE id=?", (uid,)).fetchone()
            if not row or row[0] != name:
                db.execute("INSERT OR REPLACE INTO users VALUES(?,?)", (uid, name))
                bump()
            allowed = members()
        if api and allowed and uid not in allowed:
            self.reply(403, {"code": "noaccess", "error": "Kein Zugriff"})
            return None
        return uid

    def current(self, query):
        if query.get("v", [""])[0] == API:
            return True
        self.reply(409, {"code": "reload", "error": "Die App wurde aktualisiert. Bitte neu laden."})
        return False

    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        user = self.user(api=url.path != "/")
        if user is None:
            return
        if url.path == "/":
            with open(WEB, "rb") as f:
                body = f.read()
            csp = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; font-src data:; "
                   "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'")
            self.reply(200, body, "text/html; charset=utf-8", [("Content-Security-Policy", csp)])
        elif url.path == "/api/state":
            if not self.current(query):
                return
            with lock:
                body = {"same": True} if query.get("rev", [""])[0] == str(revision()) else state(user)
            self.reply(200, body)
        elif url.path == "/api/icons":
            self.reply(200, find_icons(query.get("q", [""])[0]))
        elif url.path == "/api/backup":
            with lock:
                body = state(user)
            for key in ("rev", "busy", "users", "me", "focus", "members", "old", "api"):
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
        url = urlsplit(self.path)
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self.reply(411, {"error": "Länge fehlt"})
        # JSON als Pflicht verhindert, dass fremde Webseiten heimlich Formulare absenden
        if url.path != "/api/sync" or "application/json" not in self.headers.get("Content-Type", ""):
            return self.reply(404, {"error": "Nicht gefunden"})
        if not 0 <= size <= MAX_BODY:
            return self.reply(413, {"error": "Zu groß"})
        if not self.current(parse_qs(url.query)):
            return None
        try:
            ops = json.loads(self.rfile.read(size))["ops"]
            if not isinstance(ops, list) or not all(isinstance(o, dict) for o in ops):
                raise ValueError
        except (ValueError, KeyError, TypeError, RecursionError):
            return self.reply(400, {"error": "Ungültige Daten"})
        with lock:
            body = sync(user, ops)
        return self.reply(200, body)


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
