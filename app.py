import hashlib
import os
import random
import time
import sqlite3
from urllib.parse import urlparse
import requests
from flask import Flask, render_template, request, jsonify, session
from flask_socketio import SocketIO, emit, join_room

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:
    psycopg2 = None
    RealDictCursor = None

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "kle_sekre_tes_lokal_2026")
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = bool(os.environ.get("RENDER"))

socketio = SocketIO(
    app,
    cors_allowed_origins="*",
    async_mode="threading",
    ping_timeout=60,
    ping_interval=25,
)

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
USE_POSTGRES = bool(DATABASE_URL)

ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "jhonphanord@gmail.com").strip().lower()

BREVO_API_KEY = os.environ.get("BREVO_API_KEY", "").strip()
BREVO_SENDER_EMAIL = os.environ.get("BREVO_SENDER_EMAIL", "jhonphanordb@gmail.com").strip()
BREVO_SENDER_NAME = os.environ.get("BREVO_SENDER_NAME", "kersonkominikasyon").strip()

CLOUDINARY_CLOUD_NAME = os.environ.get("CLOUDINARY_CLOUD_NAME", "").strip()
CLOUDINARY_API_KEY = os.environ.get("CLOUDINARY_API_KEY", "").strip()
CLOUDINARY_API_SECRET = os.environ.get("CLOUDINARY_API_SECRET", "").strip()

DB_NAME = "chat_app.db"
UPLOAD_FOLDER = "static/uploads"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)


class DBWrapper:
    def __init__(self, conn, is_postgres):
        self.conn = conn
        self.is_postgres = is_postgres

    def _sql(self, query):
        if self.is_postgres:
            return query.replace("?", "%s")
        return query

    def execute(self, query, params=()):
        sql = self._sql(query)
        if self.is_postgres:
            cur = self.conn.cursor(cursor_factory=RealDictCursor)
            cur.execute(sql, params)
            return cur
        return self.conn.execute(sql, params)

    def commit(self):
        self.conn.commit()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type:
            self.conn.rollback()
        else:
            self.conn.commit()
        self.conn.close()


def get_db():
    if USE_POSTGRES:
        if psycopg2 is None:
            raise RuntimeError("Enstale psycopg2-binary pou itilize DATABASE_URL")
        normalized_url = DATABASE_URL
        if normalized_url.startswith("postgres://"):
            normalized_url = "postgresql://" + normalized_url[len("postgres://"):]
        parsed = urlparse(normalized_url)
        host = (parsed.hostname or "").lower()
        sslmode = "disable" if host in {"localhost", "127.0.0.1", ""} else "require"
        conn = psycopg2.connect(normalized_url, sslmode=sslmode)
        return DBWrapper(conn, True)

    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return DBWrapper(conn, False)


def init_db():
    with get_db() as db:
        if USE_POSTGRES:
            db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    contact TEXT PRIMARY KEY,
                    name TEXT,
                    pic TEXT,
                    otp TEXT,
                    otp_exp DOUBLE PRECISION
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS friend_requests (
                    id SERIAL PRIMARY KEY,
                    sender TEXT,
                    receiver TEXT,
                    status TEXT,
                    UNIQUE(sender, receiver)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS messages (
                    id SERIAL PRIMARY KEY,
                    sender TEXT,
                    receiver TEXT,
                    text TEXT,
                    timestamp DOUBLE PRECISION,
                    deleted_by_sender INTEGER DEFAULT 0,
                    deleted_by_receiver INTEGER DEFAULT 0,
                    is_read INTEGER DEFAULT 0
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS announcements (
                    id SERIAL PRIMARY KEY,
                    title TEXT,
                    body TEXT,
                    image_url TEXT,
                    updated_at DOUBLE PRECISION
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS home_settings (
                    id SERIAL PRIMARY KEY,
                    hero_title TEXT,
                    hero_subtitle TEXT,
                    hero_image_url TEXT,
                    updated_at DOUBLE PRECISION
                )
            """)
        else:
            db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    contact TEXT PRIMARY KEY,
                    name TEXT,
                    pic TEXT,
                    otp TEXT,
                    otp_exp REAL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS friend_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sender TEXT,
                    receiver TEXT,
                    status TEXT,
                    UNIQUE(sender, receiver)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sender TEXT,
                    receiver TEXT,
                    text TEXT,
                    timestamp REAL,
                    deleted_by_sender INTEGER DEFAULT 0,
                    deleted_by_receiver INTEGER DEFAULT 0,
                    is_read INTEGER DEFAULT 0
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS announcements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT,
                    body TEXT,
                    image_url TEXT,
                    updated_at REAL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS home_settings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    hero_title TEXT,
                    hero_subtitle TEXT,
                    hero_image_url TEXT,
                    updated_at REAL
                )
            """)
            cols = [r["name"] for r in db.execute("PRAGMA table_info(messages)").fetchall()]
            if "deleted_by_sender" not in cols:
                db.execute("ALTER TABLE messages ADD COLUMN deleted_by_sender INTEGER DEFAULT 0")
            if "deleted_by_receiver" not in cols:
                db.execute("ALTER TABLE messages ADD COLUMN deleted_by_receiver INTEGER DEFAULT 0")
            if "is_read" not in cols:
                db.execute("ALTER TABLE messages ADD COLUMN is_read INTEGER DEFAULT 1")


init_db()


def display_name_from(contact: str, name: str | None) -> str:
    clean_name = (name or "").strip()
    if clean_name and "@" not in clean_name:
        return clean_name
    base = clean_name or (contact or "").strip()
    return base.split("@")[0] if "@" in base else base


def upload_image_file(file_storage, folder: str, prefix: str) -> str:
    ext = os.path.splitext(file_storage.filename or "")[1].lower()
    if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        raise ValueError("Fòma imaj la pa sipòte")

    safe_prefix = prefix.replace("@", "_").replace("+", "").replace(" ", "")
    ts_str = str(int(time.time()))

    if CLOUDINARY_CLOUD_NAME and CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET:
        public_id = f"{safe_prefix}_{ts_str}"
        to_sign = f"folder={folder}&public_id={public_id}&timestamp={ts_str}{CLOUDINARY_API_SECRET}"
        signature = hashlib.sha1(to_sign.encode("utf-8")).hexdigest()

        file_storage.stream.seek(0)
        resp = requests.post(
            f"https://api.cloudinary.com/v1_1/{CLOUDINARY_CLOUD_NAME}/image/upload",
            data={
                "api_key": CLOUDINARY_API_KEY,
                "timestamp": ts_str,
                "folder": folder,
                "public_id": public_id,
                "signature": signature,
            },
            files={
                "file": (
                    file_storage.filename or f"{public_id}{ext}",
                    file_storage.stream,
                    file_storage.mimetype or "application/octet-stream",
                )
            },
            timeout=20,
        )
        resp.raise_for_status()
        payload = resp.json()
        secure_url = payload.get("secure_url")
        if not secure_url:
            raise RuntimeError("Cloudinary pa retounen secure_url")
        return secure_url

    filename = f"{safe_prefix}_{ts_str}{ext}"
    filepath = os.path.join(UPLOAD_FOLDER, filename)
    file_storage.stream.seek(0)
    file_storage.save(filepath)
    return f"/{filepath}"


def send_verification_email(recipient_email: str, code: str) -> tuple[bool, str]:
    if not BREVO_API_KEY:
        print(f"\n[FALLBACK LOCAL - KÒD KONFIMASYON POU {recipient_email}] ---> {code}\n")
        return True, "Kòd voye (mòd lokal)"

    try:
        resp = requests.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={
                "accept": "application/json",
                "api-key": BREVO_API_KEY,
                "content-type": "application/json",
            },
            json={
                "sender": {"name": BREVO_SENDER_NAME, "email": BREVO_SENDER_EMAIL},
                "to": [{"email": recipient_email}],
                "subject": "Kòd konfimasyon kont ou",
                "htmlContent": (
                    f"<div style='font-family:sans-serif;line-height:1.5'>"
                    f"<h3>Kòd konfimasyon ou</h3>"
                    f"<p>Men kòd 6 chif pou konfime imel ou a: "
                    f"<strong style='font-size:20px;letter-spacing:3px'>{code}</strong></p>"
                    f"<p>Kòd sa a ekspire nan 5 minit.</p>"
                    f"</div>"
                ),
            },
            timeout=15,
        )
        if resp.status_code in (200, 201, 202):
            return True, "Kòd konfimasyon voye nan imel ou!"
        print(f"[BREVO ERROR {resp.status_code}] {resp.text}")
        return False, "Pa kapab voye imel konfimasyon an kounye a."
    except requests.RequestException as exc:
        print(f"[BREVO REQUEST ERROR] {exc}")
        return False, "Erè rezo lè n ap voye imel la."


@app.route("/favicon.ico")
def favicon():
    return "", 204


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/announcement", methods=["GET"])
def get_announcement():
    with get_db() as db:
        row = db.execute(
            "SELECT id, title, body, image_url, updated_at FROM announcements ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if not row:
        return jsonify({})
    return jsonify(dict(row))


@app.route("/api/announcement", methods=["POST"])
def save_announcement():
    me = (session.get("user") or "").strip().lower()
    if not me:
        return jsonify({"error": "Pa konekte"}), 401

    if me != ADMIN_EMAIL:
        return jsonify({"error": "Se jhonphanord@gmail.com sèlman ki ka modifye anons la."}), 403

    title = request.form.get("title", "").strip()
    body = request.form.get("body", "").strip()
    remove_image = request.form.get("remove_image") == "1"

    image_url = None
    if "image" in request.files:
        f = request.files["image"]
        if f.filename:
            try:
                image_url = upload_image_file(f, "kersonkominikasyon/announcements", "anons")
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            except Exception as exc:
                print(f"[ANNOUNCEMENT UPLOAD ERROR] {exc}")
                return jsonify({"error": "Pa kapab telechaje imaj anons lan kounye a."}), 502

    ts = time.time()
    with get_db() as db:
        old = db.execute(
            "SELECT id, image_url FROM announcements ORDER BY id DESC LIMIT 1"
        ).fetchone()

        if not image_url and old and not remove_image:
            image_url = old["image_url"]
        if remove_image:
            image_url = ""

        if old:
            db.execute(
                "UPDATE announcements SET title = ?, body = ?, image_url = ?, updated_at = ? WHERE id = ?",
                (title, body, image_url or "", ts, old["id"]),
            )
        else:
            db.execute(
                "INSERT INTO announcements (title, body, image_url, updated_at) VALUES (?, ?, ?, ?)",
                (title, body, image_url or "", ts),
            )

    payload = {
        "title": title,
        "body": body,
        "image_url": image_url or "",
        "updated_at": ts,
    }
    socketio.emit("announcement_updated", payload)
    return jsonify(payload)


@app.route("/api/home-settings", methods=["GET"])
def get_home_settings():
    with get_db() as db:
        row = db.execute(
            "SELECT hero_title, hero_subtitle, hero_image_url FROM home_settings ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if not row:
        return jsonify({})
    return jsonify(dict(row))


@app.route("/api/home-settings", methods=["POST"])
def save_home_settings():
    me = (session.get("user") or "").strip().lower()
    if not me:
        return jsonify({"error": "Pa konekte"}), 401
    if me != ADMIN_EMAIL:
        return jsonify({"error": "Se jhonphanord@gmail.com sèlman ki ka modifye paj akèy la."}), 403

    hero_title = request.form.get("hero_title", "").strip()
    hero_subtitle = request.form.get("hero_subtitle", "").strip()
    hero_image_url = None

    if "hero_image" in request.files:
        f = request.files["hero_image"]
        if f.filename:
            try:
                hero_image_url = upload_image_file(f, "kersonkominikasyon/home", "hero")
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            except Exception as exc:
                print(f"[HOME UPLOAD ERROR] {exc}")
                return jsonify({"error": "Pa kapab telechaje imaj paj akèy la kounye a."}), 502

    ts = time.time()
    with get_db() as db:
        old = db.execute("SELECT id, hero_image_url FROM home_settings ORDER BY id DESC LIMIT 1").fetchone()
        if not hero_image_url and old:
            hero_image_url = old["hero_image_url"]
        if old:
            db.execute(
                "UPDATE home_settings SET hero_title = ?, hero_subtitle = ?, hero_image_url = ?, updated_at = ? WHERE id = ?",
                (hero_title, hero_subtitle, hero_image_url or "", ts, old["id"]),
            )
        else:
            db.execute(
                "INSERT INTO home_settings (hero_title, hero_subtitle, hero_image_url, updated_at) VALUES (?, ?, ?, ?)",
                (hero_title, hero_subtitle, hero_image_url or "", ts),
            )

    payload = {
        "hero_title": hero_title,
        "hero_subtitle": hero_subtitle,
        "hero_image_url": hero_image_url or "",
    }
    socketio.emit("home_updated", payload)
    return jsonify(payload)


@app.route("/api/send-code", methods=["POST"])
def send_code():
    data = request.get_json(silent=True) or {}
    contact = data.get("contact", "").strip().lower()
    if not contact or "@" not in contact:
        return jsonify({"error": "Antre yon adrès imel valid"}), 400

    code = str(random.randint(100000, 999999))
    exp = time.time() + 300

    with get_db() as db:
        user = db.execute("SELECT * FROM users WHERE contact = ?", (contact,)).fetchone()
        if not user:
            default_name = contact.split("@")[0]
            db.execute(
                "INSERT INTO users (contact, name, pic, otp, otp_exp) VALUES (?, ?, ?, ?, ?)",
                (contact, default_name, "", code, exp),
            )
        else:
            db.execute(
                "UPDATE users SET otp = ?, otp_exp = ? WHERE contact = ?",
                (code, exp, contact),
            )

    sent, msg = send_verification_email(contact, code)
    if not sent:
        return jsonify({"error": msg}), 502

    return jsonify({"message": msg})


@app.route("/api/verify-code", methods=["POST"])
def verify_code():
    data = request.get_json(silent=True) or {}
    contact = data.get("contact", "").strip().lower()
    code = data.get("code", "").strip()

    with get_db() as db:
        user = db.execute("SELECT * FROM users WHERE contact = ?", (contact,)).fetchone()
        if not user or user["otp"] != code or time.time() > user["otp_exp"]:
            return jsonify({"error": "Kòd la pa bon oswa li ekspire"}), 401

        db.execute("UPDATE users SET otp = NULL WHERE contact = ?", (contact,))

    session["user"] = contact
    return jsonify({
        "contact": user["contact"],
        "name": display_name_from(user["contact"], user["name"]),
        "pic": user["pic"],
    })


@app.route("/api/me")
def get_me():
    contact = session.get("user")
    if not contact:
        return jsonify({"error": "Pa konekte"}), 401
    with get_db() as db:
        user = db.execute(
            "SELECT contact, name, pic FROM users WHERE contact = ?", (contact,)
        ).fetchone()
        if not user:
            return jsonify({"error": "Pa jwenn itilizatè"}), 404
        data = dict(user)
        data["name"] = display_name_from(data["contact"], data.get("name"))
        return jsonify(data)


@app.route("/api/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/profile", methods=["POST"])
def update_profile():
    contact = session.get("user")
    if not contact:
        return jsonify({"error": "Pa konekte"}), 401

    name = request.form.get("name", "").strip()
    pic_url = None

    if "photo" in request.files:
        f = request.files["photo"]
        if f.filename:
            try:
                pic_url = upload_image_file(f, "kersonkominikasyon/avatars", contact)
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            except Exception as exc:
                print(f"[PROFILE UPLOAD ERROR] {exc}")
                return jsonify({"error": "Pa kapab telechaje foto pwofil la kounye a."}), 502

    with get_db() as db:
        if name and pic_url:
            db.execute(
                "UPDATE users SET name = ?, pic = ? WHERE contact = ?",
                (name, pic_url, contact),
            )
        elif name:
            db.execute("UPDATE users SET name = ? WHERE contact = ?", (name, contact))
        elif pic_url:
            db.execute("UPDATE users SET pic = ? WHERE contact = ?", (pic_url, contact))
        user = db.execute(
            "SELECT contact, name, pic FROM users WHERE contact = ?", (contact,)
        ).fetchone()
    data = dict(user)
    data["name"] = display_name_from(data["contact"], data.get("name"))
    return jsonify(data)


@app.route("/api/users/search")
def search_users():
    me = (session.get("user") or "").strip().lower()
    if not me:
        return jsonify({"error": "Pa konekte"}), 401

    q = (request.args.get("q") or "").strip().lower()
    like_pattern = f"%{q}%"

    with get_db() as db:
        if q:
            rows = db.execute(
                """
                SELECT contact, name, pic
                FROM users
                WHERE contact != ?
                  AND (LOWER(contact) LIKE ? OR LOWER(name) LIKE ?)
                ORDER BY name ASC, contact ASC
                LIMIT 12
                """,
                (me, like_pattern, like_pattern),
            ).fetchall()
        else:
            rows = db.execute(
                """
                SELECT contact, name, pic
                FROM users
                WHERE contact != ?
                ORDER BY name ASC, contact ASC
                LIMIT 12
                """,
                (me,),
            ).fetchall()

        rels = db.execute(
            """
            SELECT sender, receiver, status
            FROM friend_requests
            WHERE sender = ? OR receiver = ?
            """,
            (me, me),
        ).fetchall()

    rel_map = {}
    for r in rels:
        other = r["receiver"] if r["sender"] == me else r["sender"]
        if r["status"] == "accepted":
            rel_map[other] = "accepted"
        elif r["sender"] == me:
            rel_map[other] = "pending_sent"
        else:
            rel_map[other] = "pending_received"

    results = []
    for r in rows:
        item = dict(r)
        item["name"] = display_name_from(item["contact"], item.get("name"))
        item["relation"] = rel_map.get(item["contact"], "none")
        results.append(item)

    return jsonify({"users": results})


@app.route("/api/friends-data")
def friends_data():
    me = session.get("user")
    if not me:
        return jsonify({"error": "Pa konekte"}), 401

    with get_db() as db:
        incoming = db.execute(
            """
            SELECT u.contact, u.name, u.pic
            FROM friend_requests f
            JOIN users u ON f.sender = u.contact
            WHERE f.receiver = ? AND f.status = 'pending'
            """,
            (me,),
        ).fetchall()

        friends = db.execute(
            """
            SELECT u.contact, u.name, u.pic,
                   (SELECT COUNT(*) FROM messages m
                    WHERE m.sender = u.contact
                      AND m.receiver = ?
                      AND m.is_read = 0
                      AND m.deleted_by_receiver = 0) AS unread_count
            FROM friend_requests f
            JOIN users u ON (CASE WHEN f.sender = ? THEN f.receiver ELSE f.sender END) = u.contact
            WHERE (f.sender = ? OR f.receiver = ?) AND f.status = 'accepted'
            """,
            (me, me, me, me),
        ).fetchall()

    incoming_list = []
    for r in incoming:
        item = dict(r)
        item["name"] = display_name_from(item["contact"], item.get("name"))
        incoming_list.append(item)

    friends_list = []
    for r in friends:
        item = dict(r)
        item["name"] = display_name_from(item["contact"], item.get("name"))
        friends_list.append(item)

    return jsonify({
        "incoming": incoming_list,
        "friends": friends_list,
    })


@app.route("/api/friend-request", methods=["POST"])
def friend_request():
    me = session.get("user")
    if not me:
        return jsonify({"error": "Pa konekte"}), 401

    data = request.get_json(silent=True) or {}
    target = data.get("target", "").strip().lower()
    action = data.get("action", "").strip().lower()

    if not target or action not in {"send", "accept", "reject"}:
        return jsonify({"error": "Done pa konplè oswa aksyon pa valid"}), 400

    with get_db() as db:
        if action == "send":
            if target == me:
                return jsonify({"error": "Ou pa ka ajoute tèt ou"}), 400

            target_user = db.execute(
                "SELECT contact FROM users WHERE contact = ?", (target,)
            ).fetchone()
            if not target_user:
                return jsonify({"error": "Itilizatè sa a poko anrejistre"}), 404

            existing = db.execute(
                """
                SELECT status FROM friend_requests
                WHERE (sender = ? AND receiver = ?) OR (sender = ? AND receiver = ?)
                """,
                (me, target, target, me),
            ).fetchone()
            if existing:
                return jsonify({"error": f"Gen deja yon relasyon ({existing['status']})"}), 409

            db.execute(
                "INSERT INTO friend_requests (sender, receiver, status) VALUES (?, ?, 'pending')",
                (me, target),
            )
            socketio.emit("friend_request", {"from": me, "to": target}, room=target)
            return jsonify({"message": "Demand zanmi voye!"})

        if action == "accept":
            cur = db.execute(
                """
                UPDATE friend_requests
                SET status = 'accepted'
                WHERE sender = ? AND receiver = ? AND status = 'pending'
                """,
                (target, me),
            )
            if cur.rowcount == 0:
                return jsonify({"error": "Pa gen demand annatant pou aksepte"}), 404
            socketio.emit(
                "friend_request_update",
                {"from": target, "to": me, "status": "accepted"},
                room=target,
            )
            return jsonify({"message": "Nou zanmi kounye a!"})

        cur = db.execute(
            "DELETE FROM friend_requests WHERE sender = ? AND receiver = ?",
            (target, me),
        )
        if cur.rowcount == 0:
            return jsonify({"error": "Pa gen demand pou refize"}), 404
        return jsonify({"message": "Demand refize"})


@app.route("/api/messages/<friend>")
def get_messages(friend):
    me = session.get("user")
    if not me:
        return jsonify({"error": "Pa konekte"}), 401

    friend = friend.strip().lower()
    with get_db() as db:
        db.execute(
            """
            UPDATE messages
            SET is_read = 1
            WHERE sender = ? AND receiver = ? AND is_read = 0
            """,
            (friend, me),
        )

        msgs = db.execute(
            """
            SELECT id, sender, receiver, text, timestamp
            FROM messages
            WHERE (
                (sender = ? AND receiver = ? AND deleted_by_sender = 0)
                OR
                (sender = ? AND receiver = ? AND deleted_by_receiver = 0)
            )
            ORDER BY timestamp ASC
            """,
            (me, friend, friend, me),
        ).fetchall()
    return jsonify([dict(m) for m in msgs])


@app.route("/api/messages/mark-read/<friend>", methods=["POST"])
def mark_read(friend):
    me = session.get("user")
    if not me:
        return jsonify({"error": "Pa konekte"}), 401

    friend = friend.strip().lower()
    with get_db() as db:
        db.execute(
            """
            UPDATE messages
            SET is_read = 1
            WHERE sender = ? AND receiver = ? AND is_read = 0
            """,
            (friend, me),
        )
    return jsonify({"ok": True})


@app.route("/api/messages/<int:msg_id>", methods=["DELETE"])
def delete_message(msg_id):
    me = session.get("user")
    if not me:
        return jsonify({"error": "Pa konekte"}), 401

    with get_db() as db:
        msg = db.execute(
            "SELECT id, sender, receiver, deleted_by_sender, deleted_by_receiver FROM messages WHERE id = ?",
            (msg_id,),
        ).fetchone()
        if not msg:
            return jsonify({"error": "Mesaj la pa egziste"}), 404

        sender = msg["sender"]
        receiver = msg["receiver"]

        if me == sender:
            db.execute("UPDATE messages SET deleted_by_sender = 1 WHERE id = ?", (msg_id,))
        elif me == receiver:
            db.execute("UPDATE messages SET deleted_by_receiver = 1 WHERE id = ?", (msg_id,))
        else:
            return jsonify({"error": "Ou pa gen dwa efase mesaj sa a"}), 403

        updated = db.execute(
            "SELECT deleted_by_sender, deleted_by_receiver FROM messages WHERE id = ?",
            (msg_id,),
        ).fetchone()
        if updated["deleted_by_sender"] and updated["deleted_by_receiver"]:
            db.execute("DELETE FROM messages WHERE id = ?", (msg_id,))

    event_payload = {"id": msg_id, "by": me}
    socketio.emit("message_deleted", event_payload, room=sender)
    if receiver != sender:
        socketio.emit("message_deleted", event_payload, room=receiver)
    return jsonify({"ok": True, "id": msg_id})


@socketio.on("join")
def on_join(data=None):
    contact = (session.get("user") or "").strip().lower()
    if contact:
        join_room(contact)


@socketio.on("send_message")
def on_send_message(data):
    data = data or {}
    sender = (session.get("user") or "").strip().lower()
    receiver = (data.get("to") or "").strip().lower()
    text = (data.get("text") or "").strip()

    if not sender or not receiver or not text:
        emit("message_error", {"error": "Done mesaj pa konplè oswa sesyon ekspire."})
        return

    join_room(sender)

    ts = time.time()
    with get_db() as db:
        is_friend = db.execute(
            """
            SELECT 1 FROM friend_requests
            WHERE status = 'accepted'
              AND ((sender = ? AND receiver = ?) OR (sender = ? AND receiver = ?))
            """,
            (sender, receiver, receiver, sender),
        ).fetchone()
        if not is_friend:
            emit("message_error", {"error": "Ou dwe zanmi ak moun sa a pou w voye mesaj."})
            return

        if USE_POSTGRES:
            row = db.execute(
                """
                INSERT INTO messages (sender, receiver, text, timestamp, deleted_by_sender, deleted_by_receiver, is_read)
                VALUES (?, ?, ?, ?, 0, 0, 0)
                RETURNING id
                """,
                (sender, receiver, text, ts),
            ).fetchone()
            msg_id = row["id"]
        else:
            cur = db.execute(
                """
                INSERT INTO messages (sender, receiver, text, timestamp, deleted_by_sender, deleted_by_receiver, is_read)
                VALUES (?, ?, ?, ?, 0, 0, 0)
                """,
                (sender, receiver, text, ts),
            )
            msg_id = cur.lastrowid

    payload = {"id": msg_id, "sender": sender, "receiver": receiver, "text": text, "timestamp": ts}
    emit("new_message", payload, room=receiver)
    if receiver != sender:
        emit("new_message", payload, room=sender)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    print(f"Aplikasyon an louvri sou: http://127.0.0.1:{port}")
    socketio.run(app, host="0.0.0.0", port=port, debug=not USE_POSTGRES)
