
import os
import json
import sqlite3
from functools import wraps

import requests
from flask import (
    Flask,
    request,
    jsonify,
    render_template,
    redirect,
    url_for,
    session,
)
from werkzeug.security import generate_password_hash, check_password_hash


# ==================================================
# NOVA AI CONFIGURATION
# ==================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.path.join(BASE_DIR, "nova.db")

# GEMMA IS NOW THE AI POWERING NOVA
MODEL = "gemma3:1b"

OLLAMA_URL = "http://127.0.0.1:11434/api/chat"

http = requests.Session()
http.headers.update({"Content-Type": "application/json"})

app = Flask(__name__)

app.secret_key = os.environ.get(
    "NOVA_SECRET_KEY",
    "nova-local-development-key-change-before-deployment",
)

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)


# ==================================================
# DATABASE
# ==================================================

def get_db():
    db = sqlite3.connect(DATABASE, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA busy_timeout = 10000")
    return db


def init_db():
    with get_db() as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA synchronous = NORMAL")

        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL DEFAULT 'New chat',
                messages TEXT NOT NULL DEFAULT '[]',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(id)
            )
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_conversations_user_updated
            ON conversations(user_id, updated_at DESC, id DESC)
        """)

    print("Nova AI database ready.")


# ==================================================
# LOGIN REQUIRED
# ==================================================

def login_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:

            if request.path.startswith("/api/") or request.path == "/chat":
                return jsonify({"error": "Please log in"}), 401

            return redirect(url_for("login"))

        return function(*args, **kwargs)

    return wrapper


# ==================================================
# REGISTER
# ==================================================

@app.route("/register", methods=["GET", "POST"])
def register():

    if request.method == "POST":

        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        if len(username) < 3 or len(username) > 30:
            return render_template(
                "register.html",
                error="Username must be 3–30 characters.",
            )

        if len(password) < 8:
            return render_template(
                "register.html",
                error="Password must be at least 8 characters.",
            )

        try:
            with get_db() as db:
                db.execute(
                    """
                    INSERT INTO users (username, password)
                    VALUES (?, ?)
                    """,
                    (
                        username,
                        generate_password_hash(password),
                    ),
                )

            return redirect(url_for("login"))

        except sqlite3.IntegrityError:
            return render_template(
                "register.html",
                error="That username is already taken.",
            )

    return render_template("register.html")


# ==================================================
# LOGIN
# ==================================================

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        with get_db() as db:
            user = db.execute(
                "SELECT * FROM users WHERE username = ?",
                (username,),
            ).fetchone()

        if user and check_password_hash(user["password"], password):

            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]

            return redirect(url_for("home"))

        return render_template(
            "login.html",
            error="Incorrect username or password.",
        )

    return render_template("login.html")


# ==================================================
# LOGOUT
# ==================================================

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ==================================================
# HOME
# ==================================================

@app.route("/")
@login_required
def home():
    return render_template("index.html")


# ==================================================
# GET AND CREATE CONVERSATIONS
# ==================================================

@app.route("/api/conversations", methods=["GET", "POST"])
@login_required
def conversations():

    if request.method == "GET":

        with get_db() as db:
            chats = db.execute(
                """
                SELECT id, title, messages, updated_at
                FROM conversations
                WHERE user_id = ?
                ORDER BY updated_at DESC, id DESC
                """,
                (session["user_id"],),
            ).fetchall()

        conversation_list = []

        for chat in chats:
            try:
                chat_messages = json.loads(chat["messages"])
            except (TypeError, json.JSONDecodeError):
                chat_messages = []

            conversation_list.append({
                "id": chat["id"],
                "title": chat["title"],
                "messages": chat_messages,
                "updatedAt": chat["updated_at"],
            })

        return jsonify({
            "conversations": conversation_list
        })

    data = request.get_json(silent=True) or {}

    title = str(data.get("title", "New chat")).strip()[:100]
    messages = data.get("messages", [])

    if not title:
        title = "New chat"

    if not isinstance(messages, list):
        return jsonify({"error": "Invalid messages"}), 400

    with get_db() as db:
        cursor = db.execute(
            """
            INSERT INTO conversations (user_id, title, messages)
            VALUES (?, ?, ?)
            """,
            (
                session["user_id"],
                title,
                json.dumps(messages),
            ),
        )

        chat_id = cursor.lastrowid

    return jsonify({
        "id": chat_id,
        "title": title,
        "messages": messages,
    }), 201


# ==================================================
# UPDATE AND DELETE CONVERSATIONS
# ==================================================

@app.route(
    "/api/conversations/<int:chat_id>",
    methods=["GET", "PUT", "DELETE"],
)
@login_required
def conversation(chat_id):

    with get_db() as db:

        chat = db.execute(
            """
            SELECT *
            FROM conversations
            WHERE id = ? AND user_id = ?
            """,
            (chat_id, session["user_id"]),
        ).fetchone()

        if not chat:
            return jsonify({
                "error": "Conversation not found"
            }), 404

        if request.method == "GET":

            try:
                messages = json.loads(chat["messages"])
            except (TypeError, json.JSONDecodeError):
                messages = []

            return jsonify({
                "id": chat["id"],
                "title": chat["title"],
                "messages": messages,
            })

        if request.method == "PUT":

            data = request.get_json(silent=True) or {}

            try:
                existing_messages = json.loads(chat["messages"])
            except (TypeError, json.JSONDecodeError):
                existing_messages = []

            messages = data.get("messages", existing_messages)
            title = str(
                data.get("title", chat["title"])
            ).strip()[:100]

            if not title:
                title = "New chat"

            if not isinstance(messages, list):
                return jsonify({"error": "Invalid messages"}), 400

            db.execute(
                """
                UPDATE conversations
                SET title = ?,
                    messages = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND user_id = ?
                """,
                (
                    title,
                    json.dumps(messages),
                    chat_id,
                    session["user_id"],
                ),
            )

            return jsonify({"success": True})

        db.execute(
            """
            DELETE FROM conversations
            WHERE id = ? AND user_id = ?
            """,
            (chat_id, session["user_id"]),
        )

        return jsonify({"success": True})


# ==================================================
# CHAT WITH GEMMA THROUGH NOVA
# ==================================================

@app.route("/chat", methods=["POST"])
@login_required
def chat():

    data = request.get_json(silent=True) or {}
    messages = data.get("messages", [])

    if not isinstance(messages, list) or not messages:
        return jsonify({
            "error": "No messages provided"
        }), 400

    messages = messages[-20:]

    safe_messages = [
        {
            "role": "system",
            "content": (
                "You are Nova AI, a helpful, friendly and intelligent "
                "AI assistant. Give clear, useful answers. Be concise "
                "unless the user asks for detail."
            ),
        }
    ]

    for message in messages:

        if not isinstance(message, dict):
            continue

        role = message.get("role")
        content = message.get("content")

        if role not in ("user", "assistant"):
            continue

        if not isinstance(content, str) or not content.strip():
            continue

        safe_messages.append({
            "role": role,
            "content": content[:10000],
        })

    # THIS REQUEST SELECTS GEMMA, NOT QWEN
    payload = {
        "model": MODEL,
        "messages": safe_messages,
        "stream": False,
        "keep_alive": "10m",
        "options": {
            "num_predict": 512,
            "num_ctx": 4096,
            "temperature": 0.7,
        },
    }

    try:

        response = http.post(
            OLLAMA_URL,
            json=payload,
            timeout=(5, 180),
        )

        response.raise_for_status()

        result = response.json()

        answer = result.get("message", {}).get("content")

        if not isinstance(answer, str):
            return jsonify({
                "error": "Ollama returned an unexpected response."
            }), 502

        return jsonify({
            "reply": answer
        })

    except requests.ConnectionError:

        return jsonify({
            "error": (
                "Couldn't connect to Ollama. "
                "Make sure Ollama is running."
            )
        }), 503

    except requests.Timeout:

        return jsonify({
            "error": "Nova took too long to respond. Please try again."
        }), 504

    except requests.HTTPError:

        return jsonify({
            "error": (
                "Ollama returned an error. Check that "
                f"'{MODEL}' is installed."
            )
        }), 502

    except (ValueError, KeyError):

        return jsonify({
            "error": "Ollama returned an unexpected response."
        }), 502


# ==================================================
# START NOVA
# ==================================================

if __name__ == "__main__":

    init_db()

    print("--------------------------------")
    print("          NOVA AI")
    print("--------------------------------")
    print(f"AI MODEL: {MODEL}")
    print("OLLAMA: Connected through local API")
    print("WEBSITE: http://127.0.0.1:5000")
    print("--------------------------------")

    app.run(
        host="127.0.0.1",
        port=5000,
        debug=True,
        threaded=True,
    )
