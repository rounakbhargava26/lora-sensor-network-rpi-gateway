from flask import (
    Flask, jsonify, request, render_template,
    Response, redirect, url_for, session
)
from functools import wraps
from werkzeug.security import check_password_hash
from dotenv import load_dotenv
import sqlite3
import csv
import io
import os
import time
import secrets
from pathlib import Path
from datetime import datetime, timedelta

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY")

if not app.secret_key:
    raise RuntimeError("SECRET_KEY is missing from .env")

VIEWER_HASH = os.getenv("VIEWER_PASSWORD_HASH")
ADMIN_HASH = os.getenv("ADMIN_PASSWORD_HASH")

if not VIEWER_HASH or not ADMIN_HASH:
    raise RuntimeError("Password hashes are missing from .env")

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12)
)

DATABASE = BASE_DIR / "climate_data.db"
START_TIME = time.time()

NODES = ["NODE 1", "NODE 2", "NODE 3", "NODE 4"]
OFFLINE_SECONDS = 180
GATEWAY_OFFLINE_SECONDS = 90


def get_db():
    conn = sqlite3.connect(str(DATABASE))
    conn.row_factory = sqlite3.Row
    return conn


def ensure_extra_tables():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS node_names (
            node_id TEXT PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            location TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.commit()
    conn.close()


ensure_extra_tables()


def login_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if not session.get("role"):
            if request.path.startswith("/api/"):
                return jsonify({"error": "Login required"}), 401
            return redirect(url_for("login"))
        return function(*args, **kwargs)
    return wrapper


def admin_required(function):
    @wraps(function)
    @login_required
    def wrapper(*args, **kwargs):
        if session.get("role") != "admin":
            return jsonify({"error": "Administrator access required"}), 403
        return function(*args, **kwargs)
    return wrapper


@app.context_processor
def inject_csrf_token():
    if session.get("role"):
        session.setdefault("csrf_token", secrets.token_urlsafe(32))
        return {"csrf_token": session["csrf_token"]}
    return {"csrf_token": ""}


@app.route("/api/admin/reset-node", methods=["POST"])
@admin_required
def reset_node():
    submitted_token = request.headers.get("X-CSRF-Token", "")

    if not secrets.compare_digest(
        submitted_token, session.get("csrf_token", "")
    ):
        return jsonify({"error": "Invalid security token"}), 403

    data = request.get_json(silent=True) or {}
    node = data.get("node")
    confirmation = data.get("confirmation")

    if node not in NODES:
        return jsonify({"error": "Invalid node"}), 400

    if confirmation != f"DELETE {node}":
        return jsonify({"error": "Confirmation text does not match"}), 400

    conn = get_db()
    try:
        cursor = conn.execute(
            "DELETE FROM readings WHERE node_id = ?", (node,)
        )
        deleted_count = cursor.rowcount
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return jsonify({
        "success": True,
        "node": node,
        "deleted_readings": deleted_count
    })

@app.route("/login", methods=["GET", "POST"])
def login():
    error = None

    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")

        if username == "viewer" and check_password_hash(VIEWER_HASH, password):
            session.clear()
            session["role"] = "viewer"
            session.permanent = True
            return redirect(url_for("home"))

        if username == "admin" and check_password_hash(ADMIN_HASH, password):
            session.clear()
            session["role"] = "admin"
            session.permanent = True
            return redirect(url_for("home"))

        error = "Incorrect username or password."

    return render_template("login.html", error=error)


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


def get_latest_readings():
    conn = get_db()
    rows = conn.execute("""
        SELECT r.*
        FROM readings r
        INNER JOIN (
            SELECT node_id, MAX(id) AS latest_id
            FROM readings
            GROUP BY node_id
        ) latest ON r.id = latest.latest_id
    """).fetchall()
    conn.close()

    return {row["node_id"]: dict(row) for row in rows}


@app.route("/")
@login_required
def home():
    return render_template("index.html")


@app.route("/api/latest")
@login_required
def latest():
    return jsonify(get_latest_readings())


@app.route("/api/nodes")
@login_required
def nodes():
    return jsonify(NODES)


@app.route("/api/history")
@login_required
def history():
    node = request.args.get("node", "NODE 1")
    hours = request.args.get("hours", "24")

    if node not in NODES:
        return jsonify({"error": "Invalid node"}), 400

    try:
        hours = int(hours)
        if hours not in [24, 168]:
            hours = 24
    except ValueError:
        hours = 24

    cutoff = (
        datetime.now() - timedelta(hours=hours)
    ).isoformat(timespec="seconds")

    conn = get_db()
    rows = conn.execute("""
        SELECT timestamp, node_id, temperature, humidity
        FROM readings
        WHERE node_id = ? AND timestamp >= ?
        ORDER BY id ASC
    """, (node, cutoff)).fetchall()
    conn.close()

    return jsonify([dict(row) for row in rows])


@app.route("/api/summary")
@login_required
def summary():
    conn = get_db()

    total = conn.execute(
        "SELECT COUNT(*) FROM readings"
    ).fetchone()[0]

    counts = conn.execute("""
        SELECT node_id, COUNT(*) AS total
        FROM readings
        GROUP BY node_id
    """).fetchall()

    conn.close()

    latest_data = get_latest_readings()
    now = datetime.now()
    online = 0
    node_summary = {}

    for node in NODES:
        reading = latest_data.get(node)
        is_online = False
        last_seen = None

        if reading:
            last_seen = reading["timestamp"]
            try:
                last_time = datetime.fromisoformat(last_seen)
                is_online = (
                    0 <= (now - last_time).total_seconds()
                    < OFFLINE_SECONDS
                )
            except (ValueError, TypeError):
                is_online = False

        if is_online:
            online += 1

        node_summary[node] = {
            "online": is_online,
            "last_seen": last_seen,
            "reading_count": 0,
            "temperature": reading["temperature"] if reading else None,
            "humidity": reading["humidity"] if reading else None
        }

    for row in counts:
        if row["node_id"] in node_summary:
            node_summary[row["node_id"]]["reading_count"] = row["total"]

    return jsonify({
        "total_nodes": len(NODES),
        "online_nodes": online,
        "offline_nodes": len(NODES) - online,
        "total_readings": total,
        "nodes": node_summary
    })


def count_received_and_lost(sequences):
    """Count received and lost packets from a list of sequence numbers.

    The sequence number is 16-bit and counts up with every new reading.
    A forward gap of 2 to 1000 means packets were lost. A bigger jump
    (including a node restarting at 0) is treated as a restart, so it is
    not counted as loss. A repeated number is a duplicate and is ignored.
    """
    received = 0
    lost = 0
    previous = None

    for seq in sequences:
        if previous is None:
            received += 1
        else:
            gap = (seq - previous) % 65536
            if gap != 0:
                received += 1
                if 1 < gap <= 1000:
                    lost += gap - 1
        previous = seq

    return received, lost


@app.route("/api/linkhealth")
@login_required
def link_health():
    try:
        hours = int(request.args.get("hours", "24"))
    except ValueError:
        hours = 24
    hours = max(1, min(hours, 720))

    cutoff = (
        datetime.now() - timedelta(hours=hours)
    ).isoformat(timespec="seconds")

    result = {}
    conn = get_db()

    try:
        for node in NODES:
            rows = conn.execute("""
                SELECT timestamp, seq, flags, rssi, snr
                FROM packets
                WHERE node_id = ? AND timestamp >= ?
                ORDER BY id ASC
            """, (node, cutoff)).fetchall()

            newest = conn.execute("""
                SELECT timestamp, flags, rssi, snr
                FROM packets
                WHERE node_id = ?
                ORDER BY id DESC LIMIT 1
            """, (node,)).fetchone()

            received, lost = count_received_and_lost(
                [row["seq"] for row in rows]
            )
            expected = received + lost
            rssi_values = [
                row["rssi"] for row in rows if row["rssi"] is not None
            ]

            result[node] = {
                "received": received,
                "lost": lost,
                "expected": expected,
                "pdr": round(100.0 * received / expected, 1)
                       if expected else None,
                "avg_rssi": round(sum(rssi_values) / len(rssi_values), 1)
                            if rssi_values else None,
                "last_packet": newest["timestamp"] if newest else None,
                "last_rssi": newest["rssi"] if newest else None,
                "last_snr": newest["snr"] if newest else None,
                "last_flags": newest["flags"] if newest else 0
            }
    except sqlite3.OperationalError:
        # The packets table does not exist until the new gateway has run
        result = {}
    finally:
        conn.close()

    return jsonify({"hours": hours, "nodes": result})


@app.route("/api/node-names")
@login_required
def get_node_names():
    conn = get_db()
    rows = conn.execute(
        "SELECT node_id, name, location FROM node_names"
    ).fetchall()
    conn.close()

    names = {node: {"name": "", "location": ""} for node in NODES}
    for row in rows:
        if row["node_id"] in names:
            names[row["node_id"]] = {
                "name": row["name"], "location": row["location"]
            }
    return jsonify(names)


@app.route("/api/admin/node-names", methods=["POST"])
@admin_required
def save_node_names():
    submitted_token = request.headers.get("X-CSRF-Token", "")

    if not secrets.compare_digest(
        submitted_token, session.get("csrf_token", "")
    ):
        return jsonify({"error": "Invalid security token"}), 403

    data = request.get_json(silent=True) or {}
    names = data.get("names")

    if not isinstance(names, dict):
        return jsonify({"error": "Invalid data"}), 400

    cleaned = {}
    for node, value in names.items():
        if node not in NODES or not isinstance(value, dict):
            return jsonify({"error": "Invalid node"}), 400
        name = str(value.get("name", "")).strip()[:30]
        location = str(value.get("location", "")).strip()[:40]
        cleaned[node] = (name, location)

    conn = get_db()
    try:
        for node, (name, location) in cleaned.items():
            conn.execute(
                "INSERT OR REPLACE INTO node_names "
                "(node_id, name, location) VALUES (?, ?, ?)",
                (node, name, location)
            )
        conn.commit()
    finally:
        conn.close()

    return jsonify({"success": True})


@app.route("/api/gateway")
@login_required
def gateway_status():
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT started_at, last_heartbeat FROM gateway_status WHERE id = 1"
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    conn.close()

    if not row:
        return jsonify({
            "status": "unknown",
            "uptime_seconds": None,
            "last_heartbeat": None
        })

    try:
        now = datetime.now()
        beat = datetime.fromisoformat(row["last_heartbeat"])
        started = datetime.fromisoformat(row["started_at"])
        age = (now - beat).total_seconds()
        online = 0 <= age < GATEWAY_OFFLINE_SECONDS
        uptime = int((now - started).total_seconds()) if online else None
    except (ValueError, TypeError):
        return jsonify({
            "status": "unknown",
            "uptime_seconds": None,
            "last_heartbeat": None
        })

    return jsonify({
        "status": "online" if online else "offline",
        "uptime_seconds": uptime,
        "last_heartbeat": row["last_heartbeat"]
    })


@app.route("/api/compare")
@login_required
def compare():
    latest_data = get_latest_readings()
    result = []

    for node in NODES:
        reading = latest_data.get(node)

        result.append({
            "node": node,
            "temperature": reading["temperature"] if reading else None,
            "humidity": reading["humidity"] if reading else None
        })

    return jsonify(result)


@app.route("/api/health")
@login_required
def health():
    conn = get_db()
    total = conn.execute(
        "SELECT COUNT(*) FROM readings"
    ).fetchone()[0]
    conn.close()

    uptime = int(time.time() - START_TIME)

    return jsonify({
        "status": "online",
        "service": "Flask dashboard",
        "uptime_seconds": uptime,
        "total_readings": total,
        "database": "connected"
    })


@app.route("/api/export")
@login_required
def export_csv():
    node = request.args.get("node", "ALL")
    conn = get_db()

    columns = ("timestamp, node_id, temperature, humidity, "
               "seq, rssi, snr, battery_mv, flags")

    if node == "ALL":
        rows = conn.execute(f"""
            SELECT {columns}
            FROM readings
            ORDER BY id ASC
        """).fetchall()
    elif node in NODES:
        rows = conn.execute(f"""
            SELECT {columns}
            FROM readings
            WHERE node_id = ?
            ORDER BY id ASC
        """, (node,)).fetchall()
    else:
        conn.close()
        return jsonify({"error": "Invalid node"}), 400

    conn.close()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Timestamp", "Node", "Temperature (C)", "Humidity (%)",
        "Sequence", "RSSI (dBm)", "SNR (dB)", "Battery (mV)", "Flags"
    ])

    for row in rows:
        writer.writerow([
            row["timestamp"], row["node_id"],
            row["temperature"], row["humidity"],
            row["seq"], row["rssi"], row["snr"],
            row["battery_mv"], row["flags"]
        ])

    filename = f"climate_data_{node.lower().replace(' ', '_')}.csv"

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={
            "Content-Disposition":
                f"attachment; filename={filename}"
        }
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)