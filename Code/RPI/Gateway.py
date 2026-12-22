import serial
import time
import sqlite3
from datetime import datetime
from pathlib import Path

# =====================================
# CONFIGURATION
# =====================================

BASE_DIR = Path(__file__).resolve().parent
SERIAL_PORT = "/dev/ttyUSB0"
BAUD_RATE = 115200
DATABASE = str(BASE_DIR / "climate_data.db")

FLAG_SENSOR_FAULT = 0x01
FLAG_LOW_BATTERY = 0x02
FLAG_RETRY = 0x04

# Last sequence number seen per node, used to ignore duplicate retries
last_seq = {}


# =====================================
# DATABASE SETUP (safe to run on an existing database)
# =====================================

def connect():
    return sqlite3.connect(DATABASE, timeout=10)


def setup_database():
    conn = connect()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS readings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            node_id TEXT NOT NULL,
            temperature REAL NOT NULL,
            humidity REAL NOT NULL
        )
    """)

    # Add the new columns to the existing readings table if missing
    existing = {row[1] for row in conn.execute("PRAGMA table_info(readings)")}
    for column, kind in [("seq", "INTEGER"), ("rssi", "REAL"),
                         ("snr", "REAL"), ("battery_mv", "INTEGER"),
                         ("flags", "INTEGER")]:
        if column not in existing:
            conn.execute(f"ALTER TABLE readings ADD COLUMN {column} {kind}")

    # Every valid unique packet, including sensor-fault packets.
    # Used later for packet delivery ratio and link quality.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS packets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            node_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            flags INTEGER NOT NULL,
            rssi REAL,
            snr REAL
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_packets_node ON packets(node_id, id)"
    )

    # One row that tells the dashboard the gateway is alive
    conn.execute("""
        CREATE TABLE IF NOT EXISTS gateway_status (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            started_at TEXT NOT NULL,
            last_heartbeat TEXT NOT NULL
        )
    """)

    conn.commit()
    conn.close()


# =====================================
# GATEWAY HEARTBEAT (read by the dashboard)
# =====================================

HEARTBEAT_SECONDS = 30


def mark_started():
    now = datetime.now().isoformat(timespec="seconds")
    conn = connect()
    conn.execute(
        "INSERT OR REPLACE INTO gateway_status "
        "(id, started_at, last_heartbeat) VALUES (1, ?, ?)",
        (now, now)
    )
    conn.commit()
    conn.close()


def heartbeat():
    now = datetime.now().isoformat(timespec="seconds")
    conn = connect()
    conn.execute(
        "UPDATE gateway_status SET last_heartbeat = ? WHERE id = 1", (now,)
    )
    conn.commit()
    conn.close()


# =====================================
# SAVE A VALID PACKET
# =====================================

def save_packet(node, seq, temperature, humidity, battery_mv,
                flags, rssi, snr):
    timestamp = datetime.now().isoformat(timespec="seconds")
    conn = connect()

    conn.execute(
        "INSERT INTO packets (timestamp, node_id, seq, flags, rssi, snr) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (timestamp, node, seq, flags, rssi, snr)
    )

    # Only real readings go to the readings table (dashboard charts)
    if not (flags & FLAG_SENSOR_FAULT):
        conn.execute(
            "INSERT INTO readings (timestamp, node_id, temperature, humidity, "
            "seq, rssi, snr, battery_mv, flags) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (timestamp, node, temperature, humidity,
             seq, rssi, snr, battery_mv, flags)
        )

    conn.commit()
    conn.close()
    return timestamp


# =====================================
# PARSE ONE SERIAL LINE
# DATA,NODE 1,seq,temp,hum,battery_mV,flags,rssi,snr
# =====================================

def handle_line(line):
    if not line.startswith("DATA,"):
        if line.startswith("INFO,"):
            print(line)
        return

    try:
        parts = line.split(",")
        if len(parts) != 9:
            raise ValueError("Incorrect packet format")

        node = parts[1]
        seq = int(parts[2])
        temperature = float(parts[3])
        humidity = float(parts[4])
        battery_mv = int(parts[5])
        flags = int(parts[6])
        rssi = float(parts[7])
        snr = float(parts[8])
    except (ValueError, IndexError):
        print("Invalid data packet:", line)
        return

    # A retry of a packet we already stored (our ACK was lost): ignore it
    if last_seq.get(node) == seq:
        print(f"Duplicate ignored: {node} seq {seq}")
        return
    last_seq[node] = seq

    save_packet(node, seq, temperature, humidity, battery_mv,
                flags, rssi, snr)

    print("------------------------------------")
    print("Node        :", node, f"(seq {seq})")
    if flags & FLAG_SENSOR_FAULT:
        print("Sensor fault reported")
    else:
        print("Temperature :", temperature, "C")
        print("Humidity    :", humidity, "%")
    print("Signal      :", rssi, "dBm RSSI,", snr, "dB SNR")
    if flags & FLAG_RETRY:
        print("This packet was a retry")
    print("------------------------------------\n")


# =====================================
# MAIN PROGRAM
# =====================================

setup_database()

try:
    ser = serial.Serial(SERIAL_PORT, BAUD_RATE, timeout=2)
    time.sleep(2)

    print("====================================")
    print("       LoRa Climate Net Gateway")
    print("====================================")
    print("Connected to Heltec receiver.")
    print("Database ready.")
    print("Waiting for sensor data...\n")

    mark_started()
    last_beat = time.monotonic()

    while True:
        if time.monotonic() - last_beat >= HEARTBEAT_SECONDS:
            heartbeat()
            last_beat = time.monotonic()

        line = ser.readline().decode("utf-8", errors="ignore").strip()
        if line:
            handle_line(line)

except serial.SerialException as e:
    print("Serial connection failed:", e)
    raise SystemExit(1)

except KeyboardInterrupt:
    print("\nStopping LoRa gateway...")

finally:
    if "ser" in locals() and ser.is_open:
        ser.close()
    print("Serial connection closed.")
