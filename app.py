"""River water prototype. Local web dashboard + ESP32 API + optional Firebase and Telegram."""
import csv
import hmac
import io
import json
import math
import re
import secrets
import socket
import sqlite3
import threading
import time
import urllib.request
import urllib.error
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
import sys

# Trained decision tree exported from the original synthetic-data experiment.
MODEL = {'features': ['tds_ppm', 'cloudiness_percent'], 'classes': ['ELEVATED', 'HIGH', 'LOW'], 'left': [1, 2, 3, 4, -1, -1, -1, -1, -1], 'right': [8, 7, 6, 5, -1, -1, -1, -1, -1], 'feature': [1, 0, 1, 0, -2, -2, -2, -2, -2], 'threshold': [59.95000076293945, 749.5, 29.949999809265137, 499.5, -2.0, -2.0, -2.0, -2.0, -2.0], 'value': [[0.3057199211045365, 0.5522682445759369, 0.14201183431952663], [0.5136702568351285, 0.24772162386081192, 0.23860811930405965], [0.6828193832599119, 0.0, 0.31718061674008813], [0.36283185840707965, 0.0, 0.6371681415929203], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 1.0, 0.0]], 'source': 'Synthetic threshold-labeled training data; not field validated', 'held_out_synthetic_accuracy': 1.0, 'samples': 2536}
LEVELS = {"LOW": 0, "ELEVATED": 1, "HIGH": 2}

def predict(tds, cloudiness):
    x = (tds, cloudiness)
    node = 0
    while MODEL["left"][node] != -1:
        node = (MODEL["left"][node] if x[MODEL["feature"][node]] <= MODEL["threshold"][node]
                else MODEL["right"][node])
    values = MODEL["value"][node]
    index = max(range(len(values)), key=values.__getitem__)
    return MODEL["classes"][index], round(100 * values[index] / sum(values), 1)

def screen(tds, cloudiness):
    ml, confidence = predict(tds, cloudiness)
    # Explicit demonstration guardrail, not drinking-water or environmental standards.
    rule = "HIGH" if tds >= 750 or cloudiness >= 60 else (
        "ELEVATED" if tds >= 500 or cloudiness >= 30 else "LOW")
    level = max((rule, ml), key=LEVELS.get)
    return ml, confidence, level


BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / "config.json"
DB_PATH = BASE / "river_readings.sqlite3"
DEFAULTS = {'port': 5000, 'device_key': '71adb97e5d42a9be0bedde79420c2b56ee3b151c', 'firebase_url': '', 'firebase_key_file': 'firebase_key.json', 'telegram_bot_token': '', 'telegram_chat_id': '', 'live_alert_cooldown_seconds': 120}
CONFIG = DEFAULTS.copy()
FIREBASE_APP = None
STOP = threading.Event()
DEMO_PRESETS = {"clear": (120, 8), "salty": (850, 9), "muddy": (210, 78), "polluted": (920, 85), "moderate": (530, 35)}

def load_config():
    if not CONFIG_PATH.exists():
        CONFIG_PATH.write_text(json.dumps({**DEFAULTS, "device_key": secrets.token_hex(20)}, indent=2))
        print("Created config.json. Edit it to enable Firebase/Telegram or copy the device key into the ESP32 sketch.")
    CONFIG.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig")))
    if not isinstance(CONFIG["device_key"], str) or len(CONFIG["device_key"]) < 16:
        raise ValueError("config.json: device_key must contain at least 16 characters")
    if not isinstance(CONFIG["port"], int) or not 1024 <= CONFIG["port"] <= 65535:
        raise ValueError("config.json: port must be an integer from 1024 to 65535")
    if int(CONFIG["live_alert_cooldown_seconds"]) < 30:
        raise ValueError("live_alert_cooldown_seconds must be at least 30")
    if CONFIG["firebase_url"] and not re.fullmatch(r"https://[A-Za-z0-9.-]+(?:\.firebaseio\.com|\.firebasedatabase\.app)/?", CONFIG["firebase_url"]):
        raise ValueError("firebase_url must be your HTTPS Realtime Database root URL")

@contextmanager
def database():
    conn = sqlite3.connect(DB_PATH, timeout=8)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    with database() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("""CREATE TABLE IF NOT EXISTS readings (
          id TEXT PRIMARY KEY, source TEXT NOT NULL, created REAL NOT NULL,
          tds REAL NOT NULL, cloudiness REAL NOT NULL, ml TEXT NOT NULL,
          score REAL, level TEXT NOT NULL, details TEXT NOT NULL,
          message TEXT NOT NULL, alert_status TEXT NOT NULL, alert_detail TEXT NOT NULL DEFAULT '',
          cloud_status TEXT NOT NULL, cloud_detail TEXT NOT NULL DEFAULT '',
          cloud_next REAL NOT NULL DEFAULT 0, cloud_attempts INTEGER NOT NULL DEFAULT 0,
          alert_finished REAL NOT NULL DEFAULT 0
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS reading_source ON readings(source, created)")
        # A prior process may have died after sending a message but before acknowledging it.
        conn.execute("UPDATE readings SET alert_status='unknown', alert_detail='Interrupted; check Telegram before retrying' WHERE alert_status='sending'")
        if firebase_configured():
            conn.execute("UPDATE readings SET cloud_status='queued', cloud_next=0 WHERE cloud_status='not configured'")

def firebase_configured():
    return bool(CONFIG.get("firebase_url") and (BASE / CONFIG["firebase_key_file"]).is_file())

def telegram_configured():
    return bool(str(CONFIG.get("telegram_bot_token", "")).strip() and str(CONFIG.get("telegram_chat_id", "")).strip())

def stamp(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")

def finite_number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{name} must be a number from {low} to {high}")
    return round(float(value), 2)

def row_dict(row):
    if row is None:
        return None
    return {
        "id": row["id"], "source": row["source"], "time": stamp(row["created"]),
        "tds_ppm": row["tds"], "cloudiness_percent": row["cloudiness"], "ml_prediction": row["ml"],
        "model_score": row["score"], "screening": row["level"], "details": json.loads(row["details"]),
        "telegram_message": row["message"], "telegram_status": row["alert_status"],
        "telegram_detail": row["alert_detail"], "firebase_status": row["cloud_status"],
        "firebase_detail": row["cloud_detail"],
    }

def save_reading(source, payload):
    tds = finite_number(payload.get("tds_ppm"), "tds_ppm", 0, 1000)
    cloudy = finite_number(payload.get("cloudiness_percent"), "cloudiness_percent", 0, 100)
    details = {}
    if source == "live":
        sample = payload.get("sample_id")
        if not isinstance(sample, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", sample):
            raise ValueError("sample_id must be 1-80 letters, numbers, underscores or hyphens")
        rid = "live_" + sample
        for field in ("tds_voltage", "turbidity_voltage"):
            details[field] = finite_number(payload.get(field), field, 0, 5.5)
        if type(payload.get("sensor_valid")) is not bool or type(payload.get("calibrated")) is not bool:
            raise ValueError("sensor_valid and calibrated must be booleans")
        details["sensor_valid"] = payload["sensor_valid"]
        details["calibrated"] = payload["calibrated"]
        details["sensor_note"] = str(payload.get("sensor_note", ""))[:160]
        valid = details["sensor_valid"]
    else:
        rid = "demo_" + uuid.uuid4().hex
        valid = True
        details = {"simulated": True, "scenario": str(payload.get("scenario", "custom"))}
        if type(payload.get("send_telegram", False)) is not bool:
            raise ValueError("send_telegram must be a boolean")
    ml, score, level = screen(tds, cloudy) if valid else ("NOT EVALUATED", None, "SENSOR CHECK")
    created = time.time()
    if level == "LOW":
        message = ""
        status = "not required"
    else:
        heading = "[DEMO - SIMULATED DATA]" if source == "demo" else "[ESP32 LIVE READING]"
        warning = "SENSOR CHECK" if not valid else f"{level} WATER QUALITY INDICATORS"
        message = (f"{heading}\nRiver Water Monitor: {warning}\n"
                   f"TDS: {tds:.1f} ppm (estimated)\nRelative cloudiness: {cloudy:.1f}%\n"
                   f"ML: {ml}\nTime: {stamp(created)}\n"
                   + ("Check the sensor wiring or measurement range.\n" if not valid else
                      "Inspect the water and arrange confirmatory testing if necessary.\n")
                   + ("Calibration not confirmed.\n" if source == "live" and not details["calibrated"] else "")
                   + "Demonstration screening only; does not determine drinking-water safety.")
        if source == "demo" and not payload.get("send_telegram", False):
            status = "preview only"
        else:
            status = "queued" if telegram_configured() else "not configured"
    cloud = "queued" if firebase_configured() else "not configured"
    with database() as conn:
        conn.execute("""INSERT OR IGNORE INTO readings
          (id,source,created,tds,cloudiness,ml,score,level,details,message,alert_status,cloud_status)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
          (rid, source, created, tds, cloudy, ml, score, level, json.dumps(details), message, status, cloud))
        return row_dict(conn.execute("SELECT * FROM readings WHERE id=?", (rid,)).fetchone())

def send_telegram(message):
    # Token never appears in errors returned to dashboard or logs.
    token = str(CONFIG["telegram_bot_token"]).strip()
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token):
        return False, "Bot token format is invalid"
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": str(CONFIG["telegram_chat_id"]).strip(), "text": message}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            result = json.load(response)
        if result.get("ok") is True:
            return True, f"Telegram accepted message #{result.get('result', {}).get('message_id', '?')}"
        return False, "Telegram rejected the message"
    except urllib.error.HTTPError as exc:
        return False, f"Telegram HTTP {exc.code}; check token, chat ID and /start"
    except Exception:
        return False, "Network/response error; check Telegram before sending another message"

def alert_worker():
    while not STOP.wait(0.6):
        try:
            with database() as conn:
                row = conn.execute("SELECT * FROM readings WHERE alert_status='queued' ORDER BY created LIMIT 1").fetchone()
                if row is None:
                    continue
                if row["source"] == "live":
                    last = conn.execute("SELECT MAX(alert_finished) FROM readings WHERE source='live' AND alert_status IN ('sent','failed','unknown')").fetchone()[0]
                    if last and time.time() - last < int(CONFIG["live_alert_cooldown_seconds"]):
                        conn.execute("UPDATE readings SET alert_status='cooldown', alert_detail='Live notification rate limit' WHERE id=?", (row["id"],))
                        continue
                conn.execute("UPDATE readings SET alert_status='sending' WHERE id=?", (row["id"],))
            if not telegram_configured():
                status, detail = "not configured", "Set bot token and chat ID, then restart"
            else:
                ok, detail = send_telegram(row["message"])
                status = "sent" if ok else "failed"
            with database() as conn:
                conn.execute("UPDATE readings SET alert_status=?, alert_detail=?, alert_finished=? WHERE id=?",
                             (status, detail, time.time(), row["id"]))
        except Exception as exc:
            print("Alert worker error:", type(exc).__name__)

def cloud_write(row):
    global FIREBASE_APP
    import firebase_admin
    from firebase_admin import credentials, db
    if FIREBASE_APP is None:
        FIREBASE_APP = firebase_admin.initialize_app(
            credentials.Certificate(str(BASE / CONFIG["firebase_key_file"])),
            {"databaseURL": CONFIG["firebase_url"].rstrip("/"), "httpTimeout": 12}, name="river-monitor")
    data = row_dict(row)
    data.pop("firebase_status")
    data.pop("firebase_detail")
    db.reference(f"river_water/{row['source']}/readings/{row['id']}", app=FIREBASE_APP).set(data)

def cloud_worker():
    while not STOP.wait(1):
        if not firebase_configured():
            continue
        try:
            with database() as conn:
                row = conn.execute("""SELECT * FROM readings WHERE cloud_status IN ('queued','retrying')
                    AND cloud_next<=? AND alert_status NOT IN ('queued','sending')
                    ORDER BY created LIMIT 1""", (time.time(),)).fetchone()
            if row is None:
                continue
            try:
                cloud_write(row)
            except Exception as exc:
                attempts = row["cloud_attempts"] + 1
                detail = ("Install firebase-admin using requirements.txt" if isinstance(exc, ModuleNotFoundError)
                          else f"{type(exc).__name__}: check key, database URL, network and permissions")
                with database() as conn:
                    conn.execute("UPDATE readings SET cloud_status='retrying',cloud_detail=?,cloud_next=?,cloud_attempts=? WHERE id=?",
                                 (detail, time.time() + min(300, 5 * 2 ** min(attempts, 6)), attempts, row["id"]))
            else:
                with database() as conn:
                    conn.execute("UPDATE readings SET cloud_status='synced',cloud_detail='' WHERE id=?", (row["id"],))
        except Exception as exc:
            print("Cloud worker error:", type(exc).__name__)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Avoid noisy dashboard polling.
        if self.command != "GET":
            super().log_message(format, *args)

    def respond(self, data, status=200, mime="application/json; charset=utf-8", extra=None):
        if not isinstance(data, bytes):
            data = json.dumps(data, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def local(self):
        host = self.headers.get("Host", "").split(":")[0].lower()
        return self.client_address[0] == "127.0.0.1" and host in ("127.0.0.1", "localhost")

    def read_json(self):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("Use Content-Type: application/json")
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 8192:
            raise ValueError("Invalid request size")
        self.connection.settimeout(8)
        data = json.loads(self.rfile.read(size))
        if not isinstance(data, dict):
            raise ValueError("JSON object required")
        return data

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self.respond({"ok": True})
            return
        if not self.local():
            self.respond({"error": "Open the dashboard on the server laptop at http://127.0.0.1"}, 403)
            return
        try:
            if parsed.path in ("/", "/style.css", "/script.js"):
                file, mime = {"/": ("index.html", "text/html; charset=utf-8"), "/style.css": ("style.css", "text/css"), "/script.js": ("script.js", "text/javascript")}[parsed.path]
                self.respond(WEB_FILES[file].encode("utf-8"), mime=mime)
                return
            source = parse_qs(parsed.query).get("source", ["demo"])[0]
            if source not in ("live", "demo"):
                raise ValueError("source must be live or demo")
            if parsed.path == "/api/dashboard":
                with database() as conn:
                    rows = conn.execute("SELECT * FROM readings WHERE source=? ORDER BY created DESC LIMIT 60", (source,)).fetchall()
                    counts = {r["cloud_status"]: r["n"] for r in conn.execute("SELECT cloud_status, COUNT(*) n FROM readings WHERE source=? GROUP BY cloud_status", (source,))}
                    alert = conn.execute("SELECT * FROM readings WHERE source=? AND message<>'' ORDER BY created DESC LIMIT 1", (source,)).fetchone()
                items = [row_dict(row) for row in rows]
                self.respond({"readings": items, "latest": items[0] if items else None, "last_alert": row_dict(alert),
                    "cloud_configured": firebase_configured(), "telegram_configured": telegram_configured(),
                    "cloud_counts": counts, "model_samples": MODEL["samples"], "model_accuracy": MODEL["held_out_synthetic_accuracy"]})
            elif parsed.path == "/download":
                with database() as conn:
                    rows = conn.execute("SELECT * FROM readings WHERE source=? ORDER BY created DESC", (source,)).fetchall()
                out = io.StringIO()
                fields = ["id","source","time","tds_ppm","cloudiness_percent","ml_prediction","model_score","screening","telegram_status","firebase_status"]
                writer = csv.DictWriter(out, fields, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(row_dict(row) for row in rows)
                self.respond(out.getvalue().encode("utf-8-sig"), mime="text/csv; charset=utf-8",
                             extra={"Content-Disposition": f'attachment; filename="river_{source}.csv"'})
            else:
                self.respond({"error":"Not found"}, 404)
        except ValueError as exc:
            self.respond({"error": str(exc)}, 400)
        except Exception as exc:
            print("GET:", type(exc).__name__)
            self.respond({"error":"Server error; see terminal"}, 500)

    def do_POST(self):
        try:
            path = urlparse(self.path).path
            if path == "/api/ingest":
                key = self.headers.get("X-Device-Key", "")
                if not hmac.compare_digest(key.encode(), CONFIG["device_key"].encode()):
                    self.respond({"error": "Device key mismatch"}, 401)
                    return
                self.respond(save_reading("live", self.read_json()), 201)
            elif path == "/api/demo":
                # Browser demo actions only on the laptop; no cross-origin access.
                origin = self.headers.get("Origin")
                expected = {"http://127.0.0.1:" + str(CONFIG["port"]), "http://localhost:" + str(CONFIG["port"])}
                if not self.local() or (origin and origin not in expected):
                    self.respond({"error": "Local dashboard only"}, 403)
                    return
                payload = self.read_json()
                scenario = payload.get("scenario", "custom")
                if not isinstance(scenario, str) or scenario not in (*DEMO_PRESETS, "custom"):
                    raise ValueError("Unknown demo scenario")
                if scenario in DEMO_PRESETS:
                    payload["tds_ppm"], payload["cloudiness_percent"] = DEMO_PRESETS[scenario]
                self.respond(save_reading("demo", payload), 201)
            else:
                self.respond({"error": "Not found"}, 404)
        except (ValueError, TypeError, OverflowError) as exc:
            self.respond({"error": str(exc)}, 400)
        except Exception as exc:
            print("POST:", type(exc).__name__)
            self.respond({"error":"Server error; see terminal"}, 500)

# Dashboard files are embedded below; no separate static folder is needed.
WEB_FILES = {
    'index.html': r'''
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>RiverWatch | Water Quality Monitor</title>
  <link rel="stylesheet" href="/style.css">
</head>
<body>
  <header class="topbar">
    <div class="brand"><span class="mark">≈</span><div><strong>RiverWatch</strong><small>Smart river water monitoring</small></div></div>
    <span id="connection" class="chip">Connecting…</span>
  </header>
  <main>
    <section class="intro">
      <div><p class="eyebrow">WATER QUALITY SCREENING</p><h1>River health overview</h1><p>Monitor dissolved solids, relative cloudiness, and ML screening results.</p></div>
      <div class="tabs" aria-label="Data source"><button id="tabDemo" class="active">Demo simulation</button><button id="tabLive">Live sensor</button></div>
    </section>
    <div id="sourceBanner" class="banner">Demo simulation · All readings are synthetic and separate from live ESP32 data.</div>
    <section class="metrics">
      <article class="metric"><small>Total dissolved solids</small><div class="value" id="tds">—</div><span>ppm · estimated</span><div class="track"><i id="tdsBar"></i></div></article>
      <article class="metric"><small>Relative cloudiness</small><div class="value" id="cloudy">—</div><span>% · relative, not NTU</span><div class="track"><i id="cloudBar"></i></div></article>
      <article class="metric"><small>ML prediction</small><div class="value smaller" id="prediction">—</div><span id="confidence">Decision tree</span></article>
      <article class="metric"><small>Screening level</small><div class="value smaller" id="screening">—</div><span id="calibration">Awaiting sample</span></article>
    </section>
    <div class="columns">
      <section class="panel demo-panel" id="demoPanel">
        <div class="panel-title"><h2>Simulate a water sample</h2><span class="tag">DEMO</span></div>
        <p>Select a scenario or enter custom readings.</p>
        <div class="presets">
          <button data-preset="clear"><b>Clear</b><small>120 ppm · 8%</small></button>
          <button data-preset="salty"><b>Salty</b><small>850 ppm · 9%</small></button>
          <button data-preset="muddy"><b>Muddy</b><small>210 ppm · 78%</small></button>
          <button data-preset="polluted"><b>High indicators</b><small>920 ppm · 85%</small></button>
          <button data-preset="moderate"><b>Elevated</b><small>530 ppm · 35%</small></button>
        </div>
        <form id="demoForm">
          <div class="inputs"><label>TDS (0–1000 ppm)<input id="demoTds" type="number" min="0" max="1000" step="0.1" value="920" required></label><label>Cloudiness (0–100%)<input id="demoCloudy" type="number" min="0" max="100" step="0.1" value="85" required></label></div>
          <label class="check"><input id="realAlert" type="checkbox"> Send a real Telegram message if an alert is triggered (requires credentials)</label>
          <button class="primary" id="runDemo" type="submit">Run custom simulation</button>
        </form>
        <p id="actionStatus" class="message" role="status"></p>
      </section>
      <section class="panel" id="livePanel" hidden>
        <h2>ESP32 connection</h2>
        <p>Connect the board to the same Wi-Fi as this laptop and set its server URL and device key. Readings arrive approximately every five seconds when connected.</p>
        <dl><dt>Latest sample</dt><dd id="lastTime">—</dd><dt>Sensor voltage (TDS)</dt><dd id="tdsV">—</dd><dt>Sensor voltage (turbidity, before divider)</dt><dd id="turbV">—</dd><dt>Sensor check</dt><dd id="sensorNote">—</dd></dl>
      </section>
      <section class="panel telegram">
        <div class="panel-title"><h2>Telegram notification</h2><span class="chip" id="telegramStatus">Not configured</span></div>
        <p id="telegramHelp">The latest alert will appear here.</p>
        <div class="chat"><div class="chatheader"><span class="avatar">✈</span><div><strong>RiverWatch Bot</strong><small>Notification preview</small></div></div><pre id="preview">No alert yet. Try the muddy or high-indicator demo.</pre><div class="chatfoot" id="delivery">Awaiting alert</div></div>
        <p class="subtle" id="telegramDetail"></p>
      </section>
    </div>
    <section class="panel trend">
      <div class="panel-title"><h2>Recent measurements</h2><div class="legend"><span class="blue"></span> TDS (ppm) <span class="green"></span> Cloudiness (%)</div></div>
      <canvas id="chart" role="img" aria-label="Recent TDS and cloudiness readings plotted using separate left and right axes"></canvas>
      <p id="chartEmpty">No samples in this mode yet.</p>
    </section>
    <section class="panel records">
      <div class="panel-title"><div><h2>Reading history</h2><p id="cloudStatus">Local database active.</p></div><a class="secondary" id="download" href="/download?source=demo">Export CSV</a></div>
      <div class="table-wrap"><table><thead><tr><th>Time</th><th>TDS ppm</th><th>Cloudiness %</th><th>ML</th><th>Screening</th><th>Telegram</th><th>Firebase</th></tr></thead><tbody id="rows"></tbody></table></div>
    </section>
    <footer><strong>Prototype only.</strong> Two sensors cannot detect all harmful contaminants or establish drinking-water safety. Cloudiness is a relative index; the ML model was trained on synthetic data. <span id="modelInfo"></span></footer>
  </main>
  <script src="/script.js"></script>
</body>
</html>
''',
    'script.js': r'''
"use strict";
const $ = id => document.getElementById(id);
let source = "demo", entries = [], requestVersion = 0, busy = false;
const number = (x, places=1) => x == null ? "—" : Number(x).toFixed(places);
const timeLabel = x => x ? new Date(x).toLocaleString() : "—";
const levelClass = x => x === "SENSOR CHECK" ? "sensor-check" : ["LOW","ELEVATED","HIGH"].includes(x) ? x : "";
function setValue(id, text, cls="") {
  const el = $(id); el.textContent = text; el.className = "value" + (id === "prediction" || id === "screening" ? " smaller" : "") + (cls ? " " + cls : "");
}
async function getJSON(url, options) {
  const result = await fetch(url, options), json = await result.json();
  if (!result.ok) throw new Error(json.error || "Request failed");
  return json;
}
function switchSource(next) {
  if (busy) return;
  source = next; requestVersion++;
  const demo = source === "demo";
  $("tabDemo").classList.toggle("active",demo); $("tabLive").classList.toggle("active",!demo);
  $("tabDemo").setAttribute("aria-pressed",demo); $("tabLive").setAttribute("aria-pressed",!demo);
  $("demoPanel").hidden = !demo; $("livePanel").hidden = demo;
  $("sourceBanner").classList.toggle("live",!demo);
  $("sourceBanner").textContent = demo ? "Demo simulation · All readings are synthetic and separate from live ESP32 data." : "Live sensor · Actual ESP32 samples only. Calibration is required for meaningful results.";
  $("download").href = "/download?source=" + source;
  render({readings:[],latest:null,cloud_configured:false,telegram_configured:false,cloud_counts:{}});
  refresh();
}
function render(data) {
  entries = data.readings;
  const latest = data.latest, d = latest?.details || {};
  setValue("tds",number(latest?.tds_ppm)); setValue("cloudy",number(latest?.cloudiness_percent));
  setValue("prediction",latest?.ml_prediction || "—",levelClass(latest?.ml_prediction));
  setValue("screening",latest?.screening || "—",levelClass(latest?.screening));
  $("tdsBar").style.width = (latest ? latest.tds_ppm/10 : 0) + "%";
  $("cloudBar").style.width = (latest?.cloudiness_percent || 0) + "%";
  $("confidence").textContent = latest?.model_score != null ? "Tree leaf score: " + number(latest.model_score) + "% (synthetic)" : "Decision tree";
  $("calibration").textContent = !latest ? "Awaiting sample" : source==="demo" ? "Synthetic reading" : !d.sensor_valid ? "Check sensor" : d.calibrated ? "Calibration configured" : "Calibration not confirmed";
  $("lastTime").textContent = timeLabel(latest?.time);
  $("tdsV").textContent = d.tds_voltage == null ? "—" : number(d.tds_voltage,3)+" V";
  $("turbV").textContent = d.turbidity_voltage == null ? "—" : number(d.turbidity_voltage,3)+" V";
  $("sensorNote").textContent = d.sensor_note || "—";
  if (source === "live" && latest) {
    const secs = Math.max(0, Math.round((Date.now()-new Date(latest.time).getTime())/1000));
    $("sourceBanner").textContent = secs > 20 ? "Live sensor · Last reading "+secs+" seconds ago. ESP32 may be disconnected." : "Live sensor · Last reading "+secs+" seconds ago.";
  }
  $("telegramStatus").textContent = data.telegram_configured ? "Bot configured" : "Bot not configured";
  $("telegramHelp").textContent = source==="demo" ? "Preview only by default. Check the real-message option before running a test to send to your bot." : "Elevated, high, or sensor-check results request an alert, with a live notification cooldown.";
  const alert = data.last_alert;
  $("preview").textContent = alert?.telegram_message || (source==="demo" ? "No alert yet. Try the muddy or high-indicator demo." : "No live alert has been generated.");
  $("delivery").textContent = alert ? "Delivery status: " + alert.telegram_status.toUpperCase() : "Awaiting alert";
  $("telegramDetail").textContent = alert ? timeLabel(alert.time) + (alert.telegram_detail ? " · " + alert.telegram_detail : "") : "";
  const counts = data.cloud_counts || {};
  const statusParts = Object.entries(counts).map(([k,v]) => v+" "+k);
  $("cloudStatus").textContent = "Local SQLite active · Firebase " + (data.cloud_configured ? "configured" : "not configured") + (statusParts.length ? " · " + statusParts.join(" · ") : "") + (latest?.firebase_detail ? " · "+latest.firebase_detail : "");
  $("modelInfo").textContent = data.model_samples ? " Training: "+data.model_samples+" synthetic samples; reported held-out synthetic test accuracy "+number(data.model_accuracy*100)+"%." : "";
  const tbody = $("rows");
  tbody.replaceChildren();
  if (!entries.length) {
    const tr = document.createElement("tr"), td = document.createElement("td"); td.colSpan=7; td.textContent="No readings yet. "; tr.append(td); tbody.append(tr);
  }
  for (const row of entries.slice(0,20)) {
    const tr = document.createElement("tr");
    const vals = [timeLabel(row.time), number(row.tds_ppm), number(row.cloudiness_percent),row.ml_prediction,row.screening,row.telegram_status,row.firebase_status];
    vals.forEach((v,i)=>{const td=document.createElement("td");td.textContent=v;if(i===4)td.className=levelClass(v);tr.append(td);});
    tbody.append(tr);
  }
  drawChart();
}
async function refresh() {
  const s = source, v = ++requestVersion;
  try {
    const data = await getJSON("/api/dashboard?source="+s);
    if (v !== requestVersion || source!==s) return;
    $("connection").textContent = "Dashboard online";
    render(data);
  } catch(e) {
    if(v!==requestVersion) return;
    $("connection").textContent = "Server disconnected";
    $("actionStatus").textContent = e.message;
  }
}
function drawChart() {
  const canvas=$("chart"), w=canvas.clientWidth,h=canvas.clientHeight,dpr=window.devicePixelRatio||1;
  if(!w||!h)return;
  canvas.width=w*dpr;canvas.height=h*dpr;const ctx=canvas.getContext("2d");ctx.scale(dpr,dpr);
  const values=entries.slice(0,30).reverse();
  $("chartEmpty").hidden=values.length>0;
  const left=43,right=w-37,top=14,bottom=h-28;
  ctx.font="11px Arial";ctx.textBaseline="middle";
  for(let i=0;i<=4;i++){
    const y=bottom-(bottom-top)*i/4;
    ctx.strokeStyle="#e1e9e9";ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(right,y);ctx.stroke();
    ctx.fillStyle="#2381b6";ctx.textAlign="right";ctx.fillText(String(i*250),left-5,y);
    ctx.fillStyle="#1a9e80";ctx.textAlign="left";ctx.fillText(String(i*25),right+5,y);
  }
  if(!values.length)return;
  const x=i=>values.length===1?(left+right)/2:left+(right-left)*i/(values.length-1);
  const plot=(key,max,color)=>{
    ctx.lineWidth=2.5;ctx.strokeStyle=color;ctx.fillStyle=color;ctx.beginPath();
    values.forEach((r,i)=>{const y=bottom-(bottom-top)*r[key]/max;i===0?ctx.moveTo(x(i),y):ctx.lineTo(x(i),y);});ctx.stroke();
    values.forEach((r,i)=>{const y=bottom-(bottom-top)*r[key]/max;ctx.beginPath();ctx.arc(x(i),y,3,0,Math.PI*2);ctx.fill();});
  };
  plot("tds_ppm",1000,"#2381b6");plot("cloudiness_percent",100,"#1a9e80");
  ctx.fillStyle="#5c737a";ctx.textAlign="left";ctx.fillText("Oldest",left,bottom+16);
  ctx.textAlign="right";ctx.fillText("Newest",right,bottom+16);
}
async function simulate(scenario){
  if(busy)return;
  busy=true;
  const buttons = [...document.querySelectorAll(".presets button, #runDemo, .tabs button")];
  buttons.forEach(b=>b.disabled=true);
  $("actionStatus").textContent="Generating simulated sample…";
  try{
    const reading=await getJSON("/api/demo",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({
      scenario,tds_ppm:Number($("demoTds").value),cloudiness_percent:Number($("demoCloudy").value),send_telegram:$("realAlert").checked
    })});
    $("demoTds").value=reading.tds_ppm;$("demoCloudy").value=reading.cloudiness_percent;
    $("actionStatus").textContent="Saved simulated sample · "+reading.screening+" · Telegram: "+reading.telegram_status;
    // Require a fresh explicit opt-in for each real demo alert.
    $("realAlert").checked=false;
    await refresh();
  }catch(e){$("actionStatus").textContent="Simulation failed: "+e.message;}
  finally{buttons.forEach(b=>b.disabled=false);busy=false;}
}
$("tabDemo").addEventListener("click",()=>switchSource("demo"));
$("tabLive").addEventListener("click",()=>switchSource("live"));
document.querySelectorAll("[data-preset]").forEach(b=>b.addEventListener("click",()=>simulate(b.dataset.preset)));
$("demoForm").addEventListener("submit",e=>{e.preventDefault();simulate("custom");});
window.addEventListener("resize",drawChart);
switchSource("demo");setInterval(()=>{if(!busy)refresh();},2500);
''',
    'style.css': r'''
:root{font-family:Arial,Helvetica,sans-serif;color:#163842;background:#eff5f5;font-size:15px;--teal:#08766d;--blue:#1767a0;--border:#dce6e6;--muted:#5c737a}*{box-sizing:border-box}body{margin:0}.topbar{display:flex;justify-content:space-between;align-items:center;background:#0c393e;color:white;padding:18px max(24px,calc((100vw - 1250px)/2));gap:12px}.brand{display:flex;gap:12px;align-items:center}.brand strong{font-size:21px;letter-spacing:.3px}.brand small,.chatheader small{display:block;font-size:12px;opacity:.8;margin-top:3px}.mark{display:grid;place-items:center;background:#167f78;border-radius:12px;width:44px;height:44px;font-size:37px;font-weight:bold;line-height:1}.chip,.tag{border-radius:999px;background:#e7f0ef;color:#155b55;padding:7px 11px;font-size:12px;font-weight:bold;white-space:nowrap}.topbar .chip{background:#24565a;color:#d8f9eb}main{max-width:1250px;margin:auto;padding:30px 24px}.intro{display:flex;justify-content:space-between;align-items:center;gap:15px}.eyebrow{font-size:11px;font-weight:800;color:var(--teal);letter-spacing:1.4px}h1{font-size:clamp(28px,4vw,39px);margin:6px 0}h2{font-size:20px;margin:0}p{line-height:1.5;margin:9px 0;color:var(--muted)}.tabs{display:flex;padding:4px;background:#dce8e7;border-radius:12px;white-space:nowrap;gap:3px}button,a.secondary{font:inherit;font-weight:700;border:1px solid var(--border);border-radius:9px;background:#fff;color:#245056;padding:11px 15px;cursor:pointer;text-decoration:none}button:hover,a.secondary:hover{border-color:var(--teal);background:#f0faf8}button:focus-visible,a:focus-visible,input:focus-visible{outline:3px solid #6fc5b6;outline-offset:2px}button:disabled{opacity:.6;cursor:wait}.tabs button{background:transparent;border-color:transparent}.tabs button.active{color:var(--teal);background:white;box-shadow:0 1px 5px #174d4d20}.banner{margin:22px 0 18px;padding:12px 15px;border-left:4px solid #e0a137;background:#fff7e5;color:#825913;border-radius:6px}.banner.live{border-color:#0d8d80;background:#dcf2ee;color:#0b655c}.metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}.metric,.panel{background:white;border:1px solid var(--border);border-radius:15px;padding:20px;box-shadow:0 3px 14px #183c3e06}.metric small{color:var(--muted);font-weight:700}.metric span{color:var(--muted);font-size:12px}.value{font-weight:800;font-size:34px;margin:12px 0 7px;letter-spacing:-.8px;overflow-wrap:anywhere}.value.smaller{font-size:22px;letter-spacing:0;line-height:1.4}.LOW{color:#08766d}.ELEVATED{color:#a3630c}.HIGH,.sensor-check{color:#ac3932}.track{height:6px;border-radius:6px;background:#e9efef;margin-top:16px;overflow:hidden}.track i{height:100%;width:0;display:block;background:#2381b6;border-radius:6px;transition:width .3s}#cloudBar{background:#1a9e80}.columns{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:16px}.panel-title{display:flex;justify-content:space-between;align-items:center;gap:12px}.presets{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:16px 0}.presets button{text-align:left;padding:12px 9px}.presets small{display:block;font-size:11px;font-weight:400;margin-top:5px;color:var(--muted)}.inputs{display:flex;gap:12px}.inputs label{flex:1;min-width:0;font-weight:700;font-size:12px;color:var(--muted)}input[type=number]{display:block;width:100%;padding:12px;margin:6px 0 14px;border:1px solid #c8d9d9;border-radius:9px;font-size:17px;color:#163842}.check{display:flex;align-items:flex-start;gap:9px;font-size:13px;line-height:1.5;margin:7px 0 15px}.check input{accent-color:var(--teal);width:18px;height:18px;flex-shrink:0}.primary{background:var(--teal);color:white;width:100%;border:0}.primary:hover{background:#075e57}.message{font-size:13px;color:#08766d;min-height:20px}.chat{background:#e5eee7;border-radius:13px;overflow:hidden;margin-top:16px}.chatheader{padding:13px 15px;background:#d0e3e0;display:flex;align-items:center;gap:10px}.avatar{width:34px;height:34px;display:grid;place-items:center;background:#2289b2;color:white;border-radius:50%}.chat pre{font-family:inherit;font-size:13px;line-height:1.5;background:#fff;white-space:pre-wrap;overflow-wrap:anywhere;border-radius:4px 12px 12px 12px;padding:14px;margin:14px;min-height:125px}.chatfoot{padding:0 14px 14px;font-weight:bold;font-size:12px;color:#38645f}.subtle{font-size:12px}dl{display:grid;grid-template-columns:1fr 1fr;gap:12px}dt{color:var(--muted)}dd{margin:0;font-weight:bold;overflow-wrap:anywhere}.trend,.records{margin-top:16px}.legend{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--muted)}.legend span{display:inline-block;width:12px;height:12px;border-radius:4px}.blue{background:#2381b6}.green{background:#1a9e80}#chart{display:block;width:100%;height:230px;margin-top:16px}#chartEmpty{text-align:center}.table-wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13px;text-align:left;white-space:nowrap}th{color:var(--muted);font-weight:700}td,th{padding:13px 11px;border-bottom:1px solid #e8efef}td{color:#24464c}footer{font-size:12px;color:var(--muted);line-height:1.6;padding:20px 0 4px}[hidden]{display:none!important}@media(max-width:900px){.metrics{grid-template-columns:repeat(2,1fr)}.columns{grid-template-columns:1fr}.intro{align-items:flex-start;flex-direction:column}}@media(max-width:480px){main{padding:20px 12px}.topbar{padding:14px 12px}.metric,.panel{padding:14px}.metrics{gap:8px}.presets{grid-template-columns:repeat(2,1fr)}.panel-title{flex-wrap:wrap}.value{font-size:27px}.value.smaller{font-size:18px}.tabs{width:100%}.tabs button{flex:1}.legend{flex-wrap:wrap}}
'''
}

def get_chat_ids():
    token = str(CONFIG.get("telegram_bot_token", "")).strip()
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token):
        print("Enter your BotFather token in config.json first.")
        return
    try:
        base = f"https://api.telegram.org/bot{token}"
        with urllib.request.urlopen(base + "/getMe", timeout=15) as response:
            bot = json.load(response).get("result", {})
        print("Bot: @" + bot.get("username", "(unknown)"))
        with urllib.request.urlopen(base + "/getUpdates?timeout=0", timeout=15) as response:
            updates = json.load(response).get("result", [])
        chats = {}
        for update in updates:
            msg = update.get("message") or update.get("channel_post") or {}
            chat = msg.get("chat", {})
            if "id" in chat:
                chats[chat["id"]] = chat.get("title") or chat.get("first_name") or chat.get("type", "chat")
        if chats:
            for cid, label in chats.items():
                print(f"Chat: {label} | ID: {cid}")
            print("Copy your correct chat ID (as a string) into config.json.")
        else:
            print("No chat found. Open the bot username shown above, send /start and Hello, then run this command again.")
            print("If still empty, check for another program consuming bot updates.")
    except urllib.error.HTTPError as exc:
        print(f"Telegram HTTP {exc.code}. Check token and whether another bot program/webhook is using updates.")
    except Exception:
        print("Telegram connection failed. Check internet connection and try again.")

def test_telegram():
    if not telegram_configured():
        print("Fill in telegram_bot_token and telegram_chat_id in config.json first.")
        return
    ok, detail = send_telegram("[TEST] RiverWatch Telegram connection check. No sensor data.")
    print("Success:" if ok else "Failed:", detail)

def main():
    load_config()
    init_db()
    for target in (alert_worker, cloud_worker):
        threading.Thread(target=target, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", CONFIG["port"]), Handler)
    print(f"Dashboard: http://127.0.0.1:{CONFIG['port']}")
    print("ESP32: set server URL to http://<laptop IPv4>:" + str(CONFIG["port"]) + "/api/ingest (run ipconfig)")
    print("Firebase:", "configured" if firebase_configured() else "not configured (local storage active)")
    print("Telegram:", "configured" if telegram_configured() else "not configured (demo preview available)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server.")
    finally:
        STOP.set()
        server.server_close()

if __name__ == "__main__":
    if len(sys.argv) == 1:
        main()
    elif sys.argv[1:] == ["--chat-id"]:
        load_config()
        get_chat_ids()
    elif sys.argv[1:] == ["--test-telegram"]:
        load_config()
        test_telegram()
    else:
        print("Usage: python app.py [--chat-id | --test-telegram]")
