import time
import threading
import sqlite3
import smtplib
from flask import Flask, render_template, jsonify, request
from email.mime.text import MIMEText

try:
    from hx711 import HX711
    import board
    import busio
    import adafruit_bme280
    SENSOR_AVAILABLE = True
except ImportError:
    SENSOR_AVAILABLE = False

app = Flask(__name__, template_folder="templates")
DB_FILE = "beehive_data.db"

# --- Default settings ---
DEFAULT_SETTINGS = {
    "swarm_alarm_enabled": 1,
    "swarm_weight_change": -1.5,  # kg
    "swarm_period": 900,          # seconds
    "super_alarm_enabled": 1,
    "super_zero": 0.0,
    "super_alarm_weight": 10.0,   # kg
    "sender_email": "your_address@gmail.com",
    "recipient_email": "recipient@gmail.com",
    "smtp_server": "smtp.gmail.com",
    "smtp_port": 587,
    "smtp_password": "",
    "log_rate": 900,              # seconds
    "disable_alarm": 0,
    "hive_name": "Beehive 1"
}

def setup_db():
    with sqlite3.connect(DB_FILE) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS samples (
                timestamp TEXT,
                weight REAL,
                weight1 REAL,
                weight2 REAL,
                weight3 REAL,
                weight4 REAL,
                temp_in REAL,
                hum_in REAL,
                temp_out REAL,
                hum_out REAL,
                press_in REAL,
                press_out REAL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        # Initialize settings if not present
        for k, v in DEFAULT_SETTINGS.items():
            cur = conn.execute("SELECT value FROM settings WHERE key=?", (k,))
            if cur.fetchone() is None:
                conn.execute("INSERT INTO settings(key, value) VALUES (?, ?)", (k, str(v)))

def get_setting(key):
    with sqlite3.connect(DB_FILE) as conn:
        cur = conn.execute("SELECT value FROM settings WHERE key=?", (key,))
        res = cur.fetchone()
        return float(res[0]) if key.endswith("weight") or key.endswith("zero") or key.endswith("change") or key == "log_rate" else (int(res[0]) if res and res[0].isdigit() else res[0])

def set_setting(key, value):
    with sqlite3.connect(DB_FILE) as conn:
        conn.execute("UPDATE settings SET value=? WHERE key=?", (str(value), key))

def get_all_settings():
    with sqlite3.connect(DB_FILE) as conn:
        return {k: v for k, v in conn.execute("SELECT key, value FROM settings").fetchall()}

def send_email(subject, body):
    sender = get_setting("sender_email")
    recipient = get_setting("recipient_email")
    smtp_server = get_setting("smtp_server")
    smtp_port = int(get_setting("smtp_port"))
    smtp_password = get_setting("smtp_password")
    if not sender or not recipient or not smtp_password:
        print("Email settings incomplete, cannot send email.")
        return
    msg = MIMEText(body)
    msg['Subject'] = subject
    msg['From'] = sender
    msg['To'] = recipient
    try:
        server = smtplib.SMTP(smtp_server, smtp_port)
        server.starttls()
        server.login(sender, smtp_password)
        server.sendmail(sender, [recipient], msg.as_string())
        server.quit()
        print(f"Email sent: {subject}")
    except Exception as e:
        print(f"Failed to send email: {e}")

def log_data():
    last_super = None
    last_weight = None
    while True:
        log_rate = int(get_setting("log_rate"))
        disable_alarm = int(get_setting("disable_alarm"))
        if SENSOR_AVAILABLE:
            try:
                hx1 = HX711(5, 6)
                hx2 = HX711(13, 19)
                hx3 = HX711(20, 21)
                hx4 = HX711(26, 16)
                i2c = busio.I2C(board.SCL, board.SDA)
                bme_in = adafruit_bme280.Adafruit_BME280_I2C(i2c, address=0x76)
                bme_out = adafruit_bme280.Adafruit_BME280_I2C(i2c, address=0x77)
                w1 = hx1.get_weight(5)
                w2 = hx2.get_weight(5)
                w3 = hx3.get_weight(5)
                w4 = hx4.get_weight(5)
                total_w = w1 + w2 + w3 + w4
                t_in = bme_in.temperature
                h_in = bme_in.humidity
                p_in = bme_in.pressure
                t_out = bme_out.temperature
                h_out = bme_out.humidity
                p_out = bme_out.pressure
            except Exception:
                total_w = w1 = w2 = w3 = w4 = t_in = h_in = p_in = t_out = h_out = p_out = None
        else:
            total_w = w1 = w2 = w3 = w4 = t_in = h_in = p_in = t_out = h_out = p_out = None
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with sqlite3.connect(DB_FILE) as conn:
            conn.execute("INSERT INTO samples VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (ts, total_w, w1, w2, w3, w4, t_in, h_in, t_out, h_out, p_in, p_out))
        # --- Alarm logic ---
        if not disable_alarm and total_w is not None:
            # Swarm detect
            swarm_enabled = int(get_setting("swarm_alarm_enabled"))
            swarm_change = float(get_setting("swarm_weight_change"))
            swarm_period = int(get_setting("swarm_period"))
            with sqlite3.connect(DB_FILE) as conn:
                cur = conn.execute("SELECT timestamp, weight FROM samples ORDER BY timestamp DESC LIMIT 2")
                rows = cur.fetchall()
                if len(rows) == 2:
                    t0, w0 = rows[0]
                    t1, w1_ = rows[1]
                    if w0 is not None and w1_ is not None:
                        delta = w0 - w1_
                        dt = time.mktime(time.strptime(t0, "%Y-%m-%d %H:%M:%S")) - time.mktime(time.strptime(t1, "%Y-%m-%d %H:%M:%S"))
                        if swarm_enabled and delta <= swarm_change and dt <= swarm_period:
                            send_email("Swarm detected!", f"Weight dropped by {delta:.2f}kg in {dt/60:.1f} minutes.")
            # Honey super detect
            super_enabled = int(get_setting("super_alarm_enabled"))
            super_zero = float(get_setting("super_zero"))
            super_alarm_weight = float(get_setting("super_alarm_weight"))
            super_weight = total_w - super_zero if super_zero else None
            if super_enabled and super_weight is not None and super_weight >= super_alarm_weight:
                send_email("Honey super full!", f"Honey super has reached {super_weight:.2f}kg.")

        time.sleep(log_rate)

@app.route("/")
def index():
    settings = get_all_settings()
    hive_name = settings.get("hive_name", "Beehive")
    return render_template("index.html", hive_name=hive_name, sensor_available=SENSOR_AVAILABLE)

@app.route("/data")
def data():
    with sqlite3.connect(DB_FILE) as conn:
        rows = conn.execute("SELECT * FROM samples ORDER BY timestamp DESC LIMIT 1000").fetchall()
    data = [{
        "timestamp": r[0], "weight": r[1], "weight1": r[2], "weight2": r[3],
        "weight3": r[4], "weight4": r[5], "temp_in": r[6], "hum_in": r[7],
        "temp_out": r[8], "hum_out": r[9], "press_in": r[10], "press_out": r[11]
    } for r in rows[::-1]]
    return jsonify(data)

@app.route("/settings", methods=["GET", "POST"])
def settings():
    if request.method == "POST":
        for k, v in request.json.items():
            set_setting(k, v)
        return jsonify({"status": "ok"})
    else:
        return jsonify(get_all_settings())

@app.route("/alarms", methods=["POST"])
def alarms():
    # For manual testing of alarms via web
    t = request.json.get("type")
    if t == "swarm":
        send_email("Swarm detected! (manual)", "Manual trigger from webpage.")
    elif t == "super":
        send_email("Honey super full! (manual)", "Manual trigger from webpage.")
    return jsonify({"status": "ok"})

if __name__ == "__main__":
    setup_db()
    threading.Thread(target=log_data, daemon=True).start()
    app.run(host="0.0.0.0", port=5000)
