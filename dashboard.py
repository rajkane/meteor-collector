import sqlite3
import os
import datetime
import calendar
import argparse

import math
import logging
from logging import StreamHandler
from collections import defaultdict
from flask import Flask, render_template_string, jsonify
import numpy as np
from astropy.time import Time
from astropy.coordinates import GeocentricTrueEcliptic, get_sun
from apscheduler.schedulers.background import BackgroundScheduler

app = Flask(__name__)

# Database paths within the project directory
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "hlohovec.sqlite3")

LOG_DIR = os.path.join(BASE_DIR, "logs")
os.makedirs(LOG_DIR, exist_ok=True)

# Logger
logger = logging.getLogger('meteor_dashboard')
if not logger.handlers:
    logger.setLevel(logging.INFO)
    ch = StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter('[%(asctime)s] %(levelname)s: %(message)s'))
    logger.addHandler(ch)

# Global state exposed through the Web API
state = {
    "stats": {"last_hour": 0, "today": 0, "month": 0, "last_time": "-", "last_dur": "-"},
    "top_meteors": {"longest": {}, "strongest": {}},
    "charts": {
        "h24": {"labels": [f"{h:02d}" for h in range(24)], "data": [0] * 24},
        "month": {"labels": [f"{d:02d}" for d in range(1, 31)], "data": [0] * 30}
    },
    "spectrogram_data": {
        "matrix": [[None] * 360 for _ in range(5)],
        "years": [],
        "showers": []
    }
}

# In-memory row buffer to pick up new records without reloading the whole database
memory_rows = []
last_processed_id = 0

# Filtering limits
LEGACY_BLOCKED_EVENT_IDS = {534}
MAX_CAPTURE_MS = 50_000
NON_METEOR_LOW_PEAK_RATIO = 0.20

# Spectrogram configuration
SPECTROGRAM_YEARS = 5  # Number of years shown on the vertical axis
SOLAR_LONGITUDE_BINS = 360  # Lambda_sol range 0-360 degrees on the horizontal axis
MEMORY_RETENTION_DAYS = (SPECTROGRAM_YEARS + 1) * 366
GRAVES_FREQUENCY_HZ = 143_050_000
SPEED_OF_LIGHT_M_S = 299_792_458
ELECTRON_CLASSICAL_RADIUS_M = 2.817_940_3262e-15
TRAIL_DIFFUSION_COEFFICIENT_M2_S = 2.0
TOP_RECORD_MODEL_VERSION = "7"

# Spectrogram bin details: _bin_details[row_idx][col_idx] = {"count":N, "meteors":[{...}, ...]}.
# Filled by calculate_fft_and_spectrogram and served on-demand by /api/bin.
_bin_details = [[None] * SOLAR_LONGITUDE_BINS for _ in range(SPECTROGRAM_YEARS)]
_bin_years = []
_solar_longitude_fallback_warned = False

# Major Northern-Hemisphere meteor showers: (name, solar longitude [deg])
# Sorted by ascending solar longitude for a logical legend/line order.
NORTHERN_SHOWERS = [
    ("Lyrids", 32.4),
    ("Eta Aquariids", 45.5),
    ("Arietids", 76.0),
    ("Zeta Perseids", 78.0),
    ("Alpha Cepheids", 103.0),
    ("Southern Delta Aquariids", 126.0),
    ("Perseids", 139.8),
    ("Draconids", 197.0),
    ("Orionids", 208.0),
    ("Southern Taurids", 218.0),
    ("Northern Taurids", 224.0),
    ("Leonids", 235.3),
    ("Geminids", 262.2),
    ("Ursids", 270.5),
    ("Quadrantids", 283.2),
]


def recalculate_los_speed(cur):
    """Keep LOS_speed synchronized with the measured Doppler frequency shift.

    rtl_power does not provide LOS velocity directly. It provides the spectrum;
    the collector identifies the dominant peak and stores its frequency shift.
    LOS_speed is then derived deterministically from that shift.

    The database value is stored in km/s. Historical rows are recalculated from
    freq_shift so older, incorrectly scaled LOS_speed values are corrected.
    """
    cur.execute("PRAGMA table_info(automatic_data)")
    columns = {row[1] for row in cur.fetchall()}

    if "LOS_speed" not in columns:
        cur.execute("ALTER TABLE automatic_data ADD COLUMN LOS_speed REAL")

    if "freq_shift" not in columns:
        return

    cur.execute("""
        UPDATE automatic_data
        SET LOS_speed = ROUND(
            CAST(freq_shift AS REAL) * ? / (2.0 * ? * 1000.0),
            3
        )
        WHERE freq_shift IS NOT NULL
    """, (SPEED_OF_LIGHT_M_S, GRAVES_FREQUENCY_HZ))


def _row_value(row, key, default=0):
    try:
        value = row[key]
    except Exception:
        value = row.get(key, default) if isinstance(row, dict) else default
    return default if value is None else value


def is_probable_meteor_row(row):
    """Filter out obvious capture artifacts while keeping physical parameters diagnostic."""
    lasting_ms = int(_row_value(row, "lasting_ms", 0))
    peaks_count = int(_row_value(row, "peaks_count", 0))
    lasting_scans = int(_row_value(row, "lasting_scans", 0))

    # LOS_speed is the Doppler-derived radial velocity equivalent stored
    # by collector.py. It is deliberately NOT used as a hard meteor/non-meteor
    # cut here: without an independent atmospheric-wind measurement, an
    # absolute velocity limit would be arbitrary and could reject real echoes.
    LOS_speed = _row_value(row, "LOS_speed", None)
    if LOS_speed is not None:
        try:
            LOS_speed = abs(float(LOS_speed))
            if not math.isfinite(LOS_speed):
                LOS_speed = None
        except (TypeError, ValueError):
            LOS_speed = None

    # peaks_count is the total number of real local spectral maxima accumulated
    # over the event. It is no longer artificially forced to one peak per scan
    # by collector.py, so it can be used as a meaningful event-shape feature.
    peak_ratio = (peaks_count / lasting_scans) if lasting_scans > 0 else 0.0

    # Keep the original hard safety limit for runaway/continuous captures.
    if lasting_ms <= 0 or lasting_ms >= MAX_CAPTURE_MS:
        return False

    # A long event with no detected spectral peak at all is an obvious
    # pathological capture. Do not reject long events merely because they are
    # long, and do not reject them because LOS_speed is large.
    if lasting_ms >= 10_000:
        if peaks_count <= 0:
            return False

        # For valid collector records, peak_ratio describes the amount of
        # spectral peak structure per integrated scan. A very low value on a
        # long event is suspicious, but this threshold is intentionally mild.
        if lasting_scans > 0 and peak_ratio < 0.20:
            return False

    return True


def init_top_meteor_records(cur):
    """Create persistent storage for longest and strongest meteor records."""
    cur.execute("""
        CREATE TABLE IF NOT EXISTS top_meteor_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_event_id INTEGER NOT NULL UNIQUE,
            utc_date TEXT NOT NULL,
            utc_time TEXT NOT NULL,
            lasting_ms INTEGER NOT NULL,
            max_snr REAL,
            event_score REAL,
            size_mm REAL NOT NULL,
            weight_mg REAL NOT NULL,
            q_el_per_m REAL NOT NULL,
            LOS_speed REAL,
            peaks_count INTEGER,
            recorded_at TEXT NOT NULL
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS strongest_echo_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_event_id INTEGER NOT NULL UNIQUE,
            utc_date TEXT NOT NULL,
            utc_time TEXT NOT NULL,
            lasting_ms INTEGER NOT NULL,
            max_snr REAL NOT NULL,
            event_score REAL NOT NULL,
            size_mm REAL NOT NULL,
            weight_mg REAL NOT NULL,
            q_el_per_m REAL NOT NULL,
            LOS_speed REAL,
            peaks_count INTEGER,
            recorded_at TEXT NOT NULL
        )
    """)

    # Ensure derived tables have the current LOS_speed and peaks_count columns.
    for table_name in ("top_meteor_records", "strongest_echo_records"):
        cur.execute(f"PRAGMA table_info({table_name})")
        columns = {row[1] for row in cur.fetchall()}
        if "LOS_speed" not in columns:
            cur.execute(f"ALTER TABLE {table_name} ADD COLUMN LOS_speed REAL")
        if "peaks_count" not in columns:
            cur.execute(f"ALTER TABLE {table_name} ADD COLUMN peaks_count INTEGER")

    cur.execute("""
        CREATE TABLE IF NOT EXISTS dashboard_metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS blocked_events (
            source_event_id INTEGER PRIMARY KEY,
            reason TEXT NOT NULL,
            blocked_at TEXT NOT NULL
        )
    """)
    for event_id in LEGACY_BLOCKED_EVENT_IDS:
        cur.execute("""
            INSERT OR IGNORE INTO blocked_events (source_event_id, reason, blocked_at)
            VALUES (?, 'Known artifact migrated from dashboard configuration', ?)
        """, (event_id, datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")))


def get_blocked_event_ids(cur):
    """Return the auditable set of event IDs excluded from dashboard products."""
    cur.execute("SELECT source_event_id FROM blocked_events")
    return {int(row[0]) for row in cur.fetchall()}


def normalize_utc_time_precision(cur):
    """Represent legacy second-only timestamps with explicit zero milliseconds."""
    cur.execute("""
        UPDATE automatic_data
        SET utc_time = utc_time || '.000'
        WHERE length(utc_time) = 8
    """)
    automatic_updated = cur.rowcount
    cur.execute("""
        UPDATE top_meteor_records
        SET utc_time = utc_time || '.000'
        WHERE length(utc_time) = 8
    """)
    top_updated = cur.rowcount
    if automatic_updated or top_updated:
        logger.info(
            "[DB] Normalized timestamp precision: %d events, %d top records.",
            automatic_updated, top_updated
        )


def calculate_top_meteor_values(row):
    """Calculate score and physical estimates for one filtered meteor row."""
    lasting_ms = int(_row_value(row, "lasting_ms", 0))
    dur_s = lasting_ms / 1000.0
    max_snr = _row_value(row, "max_snr", None)

    if max_snr is not None and float(max_snr) > 0 and dur_s > 0:
        event_score = dur_s * (10 ** (float(max_snr) / 10.0))
    else:
        event_score = dur_s

    wavelength_m = SPEED_OF_LIGHT_M_S / GRAVES_FREQUENCY_HZ
    q_el_per_m = (
        (4 * math.pi ** 2 * TRAIL_DIFFUSION_COEFFICIENT_M2_S * dur_s)
        / (wavelength_m ** 2 * ELECTRON_CLASSICAL_RADIUS_M)
        if dur_s > 0 else 0.0
    )
    weight_mg = dur_s * 15
    size_mm = (dur_s ** (1 / 3)) * 2.5 if dur_s > 0 else 0.0

    return {
        "lasting_ms": lasting_ms,
        "max_snr": float(max_snr) if max_snr is not None else None,
        "event_score": event_score,
        "size_mm": size_mm,
        "weight_mg": weight_mg,
        "q_el_per_m": q_el_per_m,
    }


def insert_meteor_record(cur, table_name, row, values):
    """Insert a record into one of the persistent all-time record histories."""
    recorded_at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    cur.execute(f"""
        INSERT OR IGNORE INTO {table_name} (
            source_event_id, utc_date, utc_time, lasting_ms, max_snr,
            event_score, size_mm, weight_mg, q_el_per_m, LOS_speed, peaks_count, recorded_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        int(row["id"]), row["utc_date"], row["utc_time"], values["lasting_ms"],
        values["max_snr"], values["event_score"], values["size_mm"],
        values["weight_mg"], values["q_el_per_m"],
        _row_value(row, "LOS_speed", None),
        int(_row_value(row, "peaks_count", 0)),
        recorded_at
    ))


def rebuild_top_meteor_records(cur):
    """Build independent duration and SNR-weighted record histories."""
    cur.execute("DELETE FROM top_meteor_records")
    cur.execute("DELETE FROM strongest_echo_records")
    cur.execute("""
        SELECT * FROM automatic_data
        WHERE event_status='Fall' AND lasting_ms < ?
        ORDER BY id ASC
    """, (MAX_CAPTURE_MS,))
    rows = cur.fetchall()

    blocked_event_ids = get_blocked_event_ids(cur)
    longest_duration = None
    strongest_score = None
    longest_inserted = 0
    strongest_inserted = 0
    for row in rows:
        if int(row["id"]) in blocked_event_ids or not is_probable_meteor_row(row):
            continue
        values = calculate_top_meteor_values(row)
        if longest_duration is None or values["lasting_ms"] > longest_duration:
            insert_meteor_record(cur, "top_meteor_records", row, values)
            longest_duration = values["lasting_ms"]
            longest_inserted += 1
        if values["max_snr"] is not None and (
            strongest_score is None or values["event_score"] > strongest_score
        ):
            insert_meteor_record(cur, "strongest_echo_records", row, values)
            strongest_score = values["event_score"]
            strongest_inserted += 1

    logger.info(
        "[TOP] Rebuilt %d longest and %d strongest meteor records.",
        longest_inserted, strongest_inserted
    )


def ensure_top_meteor_records(cur):
    """Rebuild derived record histories when their ranking model changes."""
    init_top_meteor_records(cur)
    cur.execute("SELECT value FROM dashboard_metadata WHERE key='top_record_model_version'")
    current = cur.fetchone()
    if current and current[0] == TOP_RECORD_MODEL_VERSION:
        return

    rebuild_top_meteor_records(cur)
    cur.execute("""
        INSERT INTO dashboard_metadata (key, value)
        VALUES ('top_record_model_version', ?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
    """, (TOP_RECORD_MODEL_VERSION,))


def update_top_meteor_records(cur, rows):
    """Append new duration and SNR-weighted all-time records."""
    cur.execute("SELECT lasting_ms FROM top_meteor_records ORDER BY id DESC LIMIT 1")
    current_longest = cur.fetchone()
    longest_duration = int(current_longest[0]) if current_longest else None
    cur.execute("SELECT event_score FROM strongest_echo_records ORDER BY id DESC LIMIT 1")
    current_strongest = cur.fetchone()
    strongest_score = float(current_strongest[0]) if current_strongest else None

    blocked_event_ids = get_blocked_event_ids(cur)
    for row in rows:
        if int(row["id"]) in blocked_event_ids or not is_probable_meteor_row(row):
            continue
        values = calculate_top_meteor_values(row)
        if longest_duration is None or values["lasting_ms"] > longest_duration:
            insert_meteor_record(cur, "top_meteor_records", row, values)
            longest_duration = values["lasting_ms"]
            logger.info("[TOP] New longest echo: ID %s (%d ms).", row["id"], longest_duration)
        if values["max_snr"] is not None and (
            strongest_score is None or values["event_score"] > strongest_score
        ):
            insert_meteor_record(cur, "strongest_echo_records", row, values)
            strongest_score = values["event_score"]
            logger.info("[TOP] New strongest echo: ID %s (score %.6g).", row["id"], strongest_score)


def get_current_top_meteor(cur, table_name):
    """Return the latest persistent record from one category for the Web API."""
    cur.execute(f"""
        SELECT source_event_id, utc_date, utc_time, lasting_ms, max_snr, size_mm, weight_mg, q_el_per_m, LOS_speed, peaks_count
        FROM {table_name}
        ORDER BY id DESC
        LIMIT 1
    """)
    row = cur.fetchone()
    if not row:
        return {}

    return {
        "id": row["source_event_id"], "duration": row["lasting_ms"],
        "snr": round(row["max_snr"], 2) if row["max_snr"] is not None else None,
        "size": round(row["size_mm"], 2), "weight": round(row["weight_mg"], 2),
        "q": f"{row['q_el_per_m']:.2e}",
        "LOS_speed": round(float(row["LOS_speed"]), 3) if row["LOS_speed"] is not None else None,
        "peaks": int(row["peaks_count"]) if row["peaks_count"] is not None else 0,
        "date": row["utc_date"], "time": row["utc_time"]
    }


def _extract_dates(rows):
    """Parse all event dates from rows into a list of datetime objects."""
    dates = []
    for row in rows:
        try:
            dates.append(datetime.datetime.strptime(row["utc_date"], "%Y-%m-%d"))
        except Exception:
            pass
    return dates


def _approximate_solar_longitude(utc_datetime):
    """Approximate solar longitude for use only if Astropy time conversion fails."""
    magic = 367 * utc_datetime.year - int(
        7 * (utc_datetime.year + int((utc_datetime.month + 9) / 12)) / 4
    ) + int(275 * utc_datetime.month / 9) + utc_datetime.day + 1721013.5
    hours = utc_datetime.hour + utc_datetime.minute / 60.0 + utc_datetime.second / 3600.0
    jd = magic + hours / 24.0
    n = jd - 2451545.0
    mean_longitude = 280.460 + 0.9856474 * n
    mean_anomaly = 357.528 + 0.9856003 * n
    longitude = mean_longitude + 1.915 * math.sin(math.radians(mean_anomaly))
    longitude += 0.020 * math.sin(2 * math.radians(mean_anomaly))
    return float(longitude % 360.0)


def _solar_longitude(utc_datetime):
    """
    Compute the solar longitude (lambda_sol) in degrees [0, 360) for a given UTC date.
    Uses Astropy solar coordinates, with an approximate fallback if unavailable.
    """
    try:
        time = Time(utc_datetime, scale="utc")
        sun = get_sun(time).transform_to(GeocentricTrueEcliptic(equinox=time))
        return float(sun.lon.deg % 360.0)
    except Exception:
        global _solar_longitude_fallback_warned
        if not _solar_longitude_fallback_warned:
            logger.warning("Astropy solar-longitude conversion failed; using approximate fallback.")
            _solar_longitude_fallback_warned = True
        return _approximate_solar_longitude(utc_datetime)

    return _approximate_solar_longitude(utc_datetime)


def calculate_fft_and_spectrogram(rows_fall):
    """Build a 5-year solar-longitude spectrogram from the fall events."""
    if not rows_fall:
        return

    try:
        # ---- Determine the 5 displayed years (most recent 5 with data) ----
        dates = _extract_dates(rows_fall)
        if not dates:
            return

        max_year = max(d.year for d in dates)
        # Most recent year displayed at the top of the spectrogram
        year_list = [max_year - i for i in range(SPECTROGRAM_YEARS)]
        year_index = {yr: idx for idx, yr in enumerate(year_list)}

        # Row-major matrix: [year_row][solar_longitude_bin] holding EVENT COUNT.
        count_matrix = [[0] * SOLAR_LONGITUDE_BINS for _ in range(SPECTROGRAM_YEARS)]
        # Parallel matrix holding the list of meteor records per bin.
        bin_meteors = [[[] for _ in range(SOLAR_LONGITUDE_BINS)] for _ in range(SPECTROGRAM_YEARS)]

        for row in rows_fall:
            try:
                dt = datetime.datetime.strptime(row["utc_date"], "%Y-%m-%d")
            except Exception:
                continue

            yr = dt.year
            if yr not in year_index:
                continue

            row_idx = year_index[yr]
            lon = _solar_longitude(dt)
            col_idx = int(lon) % SOLAR_LONGITUDE_BINS

            count_matrix[row_idx][col_idx] += 1
            bin_meteors[row_idx][col_idx].append({
                "id": row["id"],
                "date": row["utc_date"],
                "time": row["utc_time"],
                "lasting_ms": float(row["lasting_ms"]),
                "peaks_count": row["peaks_count"],
                "freq_shift": row["freq_shift"],
                "LOS_speed": row["LOS_speed"],
                "snr": row["max_snr"]
            })

        # Square-root transform to compress the dominance of very strong showers
        # (e.g. Perseids) while keeping typical events clearly visible.
        sqrt_matrix = []
        for row in count_matrix:
            sqrt_matrix.append([
                (v ** 0.5) if v else None
                for v in row
            ])

        max_sqrt = max(v for row in sqrt_matrix for v in row if v is not None)
        if max_sqrt > 0:
            normalized = []
            for row in sqrt_matrix:
                norm_row = [
                    round((v / max_sqrt) * 100.0, 1) if v is not None else None
                    for v in row
                ]
                normalized.append(norm_row)
            count_matrix = normalized

        state["spectrogram_data"] = {
            "matrix": count_matrix,
            "years": year_list,
            "showers": [{"name": name, "lon": lon} for name, lon in NORTHERN_SHOWERS]
        }

        # Store per-bin meteor lists for the on-demand /api/bin endpoint.
        global _bin_details, _bin_years
        bin_meteors_clean = []
        for r in range(SPECTROGRAM_YEARS):
            row_entry = []
            for c in range(SOLAR_LONGITUDE_BINS):
                meteors = bin_meteors[r][c]
                row_entry.append(
                    {"year": year_list[r], "lon": round(float(c), 1), "count": len(meteors), "meteors": meteors}
                    if meteors else None
                )
            bin_meteors_clean.append(row_entry)
        _bin_details = bin_meteors_clean
        _bin_years = year_list
    except Exception as e:
        logger.exception("Spectrogram error: %s", e)


def update_dashboard_state():
    """Run at 00, 15, 30, 45 minutes and load only new records from the database.

    Incremental & robust: we always select *all* rows with id greater than the
    last processed id, so the number of newly loaded records is determined by
    the database itself (1 or thousands) - no arbitrary count is assumed.
    """
    global memory_rows, last_processed_id

    logger.info("[CRON] Checking and loading the latest records from the database...")

    # On first start (fresh process) last_processed_id=0, so we load the full
    # history into memory_rows to feed the spectrogram and TOP-meteor stats.
    # After that, last_processed_id advances in memory only and every 15-min
    # cycle loads just the rows added since the last run.

    if not os.path.exists(DB_PATH):
        logger.warning("Database %s does not exist!", DB_PATH)
        return

    try:
        # Connect directly to the live database. We only read new rows
        # (id > last_processed_id), so there is no need to copy the whole file.
        # SQLite handles concurrent reads safely while the collector writes.
        conn = sqlite3.connect(DB_PATH, timeout=30)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()

        cur.execute("PRAGMA busy_timeout = 5000")
        recalculate_los_speed(cur)
        normalize_utc_time_precision(cur)
        ensure_top_meteor_records(cur)
        conn.commit()
        blocked_event_ids = get_blocked_event_ids(cur)

        # The WHERE clause does not assume a record count - it fetches every row
        # created after the bookmark, whatever the volume may be.
        if last_processed_id == 0:
            cutoff_date = (datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=MEMORY_RETENTION_DAYS)).isoformat()
            cur.execute(
                "SELECT * FROM automatic_data WHERE event_status='Fall' AND lasting_ms < ? AND utc_date >= ? ORDER BY id ASC",
                (MAX_CAPTURE_MS, cutoff_date)
            )
        else:
            cur.execute(
                "SELECT * FROM automatic_data WHERE id > ? AND event_status='Fall' AND lasting_ms < ? ORDER BY id ASC",
                (last_processed_id, MAX_CAPTURE_MS)
            )
        new_rows = cur.fetchall()

        cur.execute("SELECT COALESCE(MAX(id), 0) FROM automatic_data")
        database_last_id = int(cur.fetchone()[0])

        if new_rows:
            filtered_new = [r for r in new_rows if int(r["id"]) not in blocked_event_ids and is_probable_meteor_row(r)]
            memory_rows.extend(filtered_new)
            update_top_meteor_records(cur, filtered_new)
            conn.commit()
            logger.info(f"[CRON] Fetched {len(new_rows)} new row(s), added {len(filtered_new)}, total in memory: {len(memory_rows)}")
        else:
            logger.info("[CRON] No new records in the database.")

        last_processed_id = database_last_id

        top_data = {
            "longest": get_current_top_meteor(cur, "top_meteor_records"),
            "strongest": get_current_top_meteor(cur, "strongest_echo_records"),
        }
        conn.close()

        if not memory_rows:
            return

        rows_fall = sorted(memory_rows, key=lambda r: int(r["id"]), reverse=True)

        calculate_fft_and_spectrogram(rows_fall)

        now = datetime.datetime.now(datetime.timezone.utc)
        today = now.strftime("%Y-%m-%d")
        month = now.strftime("%Y-%m")

        today_count = sum(1 for r in rows_fall if r["utc_date"] == today)
        current_hour = now.strftime("%H")
        hour_count = sum(1 for r in rows_fall if r["utc_date"] == today and r["utc_time"].startswith(current_hour))
        month_count = sum(1 for r in rows_fall if r["utc_date"].startswith(month))

        last_meteor = rows_fall[0] if rows_fall else None
        last_time = last_meteor["utc_time"] if last_meteor else "-"
        last_dur = round(last_meteor["lasting_ms"] / 1000, 2) if last_meteor else "-"

        data_24h_map = defaultdict(int)
        for row in rows_fall:
            if row["utc_date"] == today:
                data_24h_map[row["utc_time"][0:2]] += 1
        hours = [f"{h:02d}" for h in range(24)]
        hours_data = [data_24h_map.get(h, 0) for h in hours]

        mdata_map = defaultdict(int)
        for row in rows_fall:
            if row["utc_date"].startswith(month):
                mdata_map[row["utc_date"][8:10]] += 1
        last_day = calendar.monthrange(now.year, now.month)[1]
        days_labels = [f"{d:02d}" for d in range(1, last_day + 1)]
        days_data = [mdata_map.get(d, 0) for d in days_labels]

        state["stats"] = {
            "last_hour": hour_count, "today": today_count, "month": month_count,
            "last_time": last_time, "last_dur": last_dur
        }
        state["top_meteors"] = top_data
        state["charts"]["h24"] = {"labels": hours, "data": hours_data}
        state["charts"]["month"] = {"labels": days_labels, "data": days_data}

        logger.info("[CRON] Dashboard state update successful.")
    except Exception as e:
        logger.exception("Dashboard state update failed: %s", e)


def start_scheduler():
    scheduler = BackgroundScheduler()
    scheduler.add_job(update_dashboard_state, 'cron', minute='0,15,30,45')
    scheduler.start()
    return scheduler


@app.route("/api/data")
def api():
    return jsonify(state)


@app.route("/api/bin")
def api_bin():
    """Return details of all meteors in a single spectrogram bin (on-demand)."""
    from flask import request
    try:
        r = int(request.args.get("r", -1))
        c = int(request.args.get("c", -1))
    except (TypeError, ValueError):
        return jsonify({"error": "bad params"}), 400
    if r < 0 or r >= SPECTROGRAM_YEARS or c < 0 or c >= SOLAR_LONGITUDE_BINS:
        return jsonify({"error": "out of range"}), 400
    entry = _bin_details[r][c]
    if entry is None:
        return jsonify({"year": _bin_years[r] if r < len(_bin_years) else r,
                        "lon": float(c), "count": 0, "meteors": []})
    return jsonify(entry)


@app.route("/")
def index():
    return render_template_string("""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Meteor Radar Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chartjs-chart-matrix"></script>
<script src="https://cdn.jsdelivr.net/npm/chartjs-plugin-annotation"></script>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body { background:#0b0f12; color:#e0e0e0; font-family:Arial, sans-serif; margin:0; padding:15px; }
h1 { color:#00ff88; text-align:center; margin-bottom:5px; font-size:2em; }
.station-info { text-align:center; margin-bottom:20px; font-size:14px; color:#a0a0a0; }
.grid { display:grid; grid-template-columns: repeat(auto-fit,minmax(220px,1fr)); gap:15px; margin-bottom:15px; }
.grid-2 { display:grid; grid-template-columns: 1fr; gap:15px; margin-bottom:15px; }
@media(min-width:992px){ .grid-2 { grid-template-columns: 1fr 1fr; } }
.card { background:#151a1f; padding:20px; border-radius:10px; border:1px solid #222; display:flex; flex-direction:column; justify-content:center; align-items:center; }
.card .big { font-size:80px; font-weight:bold; }
#last_hour_val { color:#00ff88; } #today_val { color:#ff8800; } #month_val { color:#0088ff; }
#last_val { font-size:30px; color:#ff44ff; font-weight:bold; text-align:center; }

.spec-card { background:#151a1f; padding:20px; border-radius:10px; border:1px solid #222; display:block; width:100%; box-sizing:border-box; align-items:stretch; position:relative; }
.spec-body { display:flex; gap:15px; width:100%; }
#spectrogram { flex:1; min-width:0; }
.shower-legend { display:grid; grid-template-columns:repeat(2, max-content); grid-auto-flow:column; grid-template-rows:repeat(8, auto); column-gap:12px; row-gap:2px; padding-top:3px; min-width:270px; font-size:10px; color:#e0e0e0; box-sizing:border-box; line-height:1.2; }
.shower-legend .legend-row { display:flex; align-items:center; gap:5px; white-space:nowrap; }
.shower-legend .legend-swatch { display:inline-block; width:9px; height:2px; flex:0 0 auto; }
.chart-title { margin:0 0 10px 0; font-size:14px; text-transform:uppercase; letter-spacing:1px; text-align:center; }
.spec-title { font-size:18px; margin-bottom:12px; }

.top-records { display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:15px; margin-bottom:20px; }
.top-card { background: linear-gradient(145deg, #1a2026, #151a1f); border: 1px solid #222; padding: 20px; border-radius: 10px; position: relative; }
.top-card h2 { color: #00ff88; margin-top: 0; text-transform: uppercase; letter-spacing: 2px; text-align: center; }
.top-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; text-align: center; }
.top-item label { display: block; color: #888; font-size: 14px; margin-bottom: 5px; }
.top-item span { font-size: 24px; font-weight: bold; color: #fff; }
.top-item .unit { font-size: 14px; color: #00ff88; margin-left: 4px; }

canvas { width:100% !important; height:250px !important; }

.spectrogram-container { width:100%; max-width:100%; height:220px; display:flex; flex-direction:column; box-sizing:border-box; background:#151a1f; padding:5px; border-radius:5px; position:relative; overflow:hidden; }
.spec-row { display:flex; flex:1; width:100%; align-items:center; margin:1px 0; position:relative; }
.spec-label { width:44px; min-width:44px; font-size:12px; color:#aaa; text-align:right; padding-right:8px; font-weight:bold; white-space:nowrap; }
.spec-bins { display:flex; flex:1; height:100%; gap:0; position:relative; overflow:hidden; }
.spec-bin { flex:1; min-width:0; height:100%; background:#333; }
.spec-bin.no-data { background:#333; }
.spec-bin.has-data { background:#16161a; }
.spec-shower-line { position:absolute; top:0; bottom:0; width:1px; background:#fff; z-index:10; pointer-events:none; box-shadow:0 0 2px rgba(0,0,0,0.8); }
.spec-lon-scale { display:flex; width:calc(100% - 44px); margin-left:44px; justify-content:space-between; font-size:11px; color:#00ff88; margin-top:6px; box-sizing:border-box; }
.spec-showers { display:flex; flex-wrap:wrap; gap:4px 14px; width:calc(100% - 44px); margin-left:44px; margin-top:8px; font-size:11px; color:#e0e0e0; box-sizing:border-box; }
.spec-shower-item { display:inline-flex; align-items:center; gap:5px; white-space:nowrap; }
.spec-shower-item::before { content:""; display:inline-block; width:10px; height:2px; background:var(--sc,#fff); }
.spec-legend { width:100%; text-align:left; font-size:10px; color:#8a8f96; margin-top:6px; }
.spec-legend .legend-key { display:inline-block; width:12px; height:12px; background:#333; border:1px solid #555; vertical-align:middle; margin-right:4px; }

.modal-overlay { position:fixed; top:0; left:0; width:100%; height:100%; background:rgba(0,0,0,0.7); z-index:1000; display:flex; align-items:center; justify-content:center; }
.modal-box { background:#151a1f; border:2px solid #00ff88; border-radius:10px; max-width:860px; width:92%; max-height:80vh; display:flex; flex-direction:column; box-shadow:0 0 25px rgba(0,255,136,0.25); }
.modal-header { display:flex; justify-content:space-between; align-items:center; padding:12px 16px; border-bottom:1px solid #222; color:#00ff88; font-weight:bold; font-size:16px; }
.modal-close { background:none; border:none; color:#fff; font-size:24px; cursor:pointer; line-height:1; }
.modal-close:hover { color:#00ff88; }
.modal-body { padding:12px 16px; overflow-y:auto; }
#binTable { width:100%; border-collapse:collapse; font-size:12px; }
#binTable th, #binTable td { border:1px solid #222; padding:6px 8px; text-align:left; }
#binTable th { background:#1d242a; color:#00ff88; position:sticky; top:0; }
#binTable td { color:#e0e0e0; }
#binTable tr:hover td { background:#1d242a; }
.bin-empty { color:#8a8f96; text-align:center; padding:20px; font-size:13px; }

@media(max-width:768px){ .card .big{font-size:50px;} #last_val{font-size:20px;}
    .top-records{ grid-template-columns:1fr; }
    .top-grid{ grid-template-columns:repeat(2, minmax(0, 1fr)); }
    .spec-lon-scale{ font-size:9px; }
    .spec-showers{ font-size:10px; gap:4px 8px; }
    .spec-shower-item{ white-space:normal; }
    .shower-legend{ grid-template-columns:1fr; grid-template-rows:none; grid-auto-flow:row; min-width:120px; }
}  

/* Tablets & monitors: lay everything in the viewport so no vertical scrolling is needed */
/* Tablets & monitors: fill the whole viewport height (works in fullscreen/F11 too) */
@media(min-width:992px){
    html, body { height:100%; }
    body { min-height:100vh; overflow:hidden; margin:0; display:flex; flex-direction:column; }
    h1 { font-size:1.5em; margin-bottom:2px; }
    .station-info { margin-bottom:6px; }
    .grid, .top-card { margin-bottom:8px; }
    #spectrogram { height:auto !important; width:100% !important; flex:1; min-height:0; }
    .grid-2 canvas { height:240px !important; }
    .card { padding:12px 16px; }
    .card .big { font-size:44px; }
    .top-card { padding:12px 20px; }
    .top-grid { gap:10px; }
    .top-item span { font-size:18px; }
    .spec-card { padding:14px 18px; display:flex; flex-direction:column; flex:1 1 auto; min-height:0; }
    .spec-body { flex:1; min-height:0; }
    .spec-title { font-size:15px; }
}
</style>
</head>
<body>

<h1>Meteor Radar Hlohovec</h1>
<div class="station-info">Antenna: 3-element Yagi | Azimuth: 260° | Elevation: 0° | RTL-SDR Blog V4 | GRAVES 143.050 MHz</div>

<div class="grid">
<div class="card">Last Hour<div class="big" id="last_hour_val">-</div></div>
<div class="card">Today<div class="big" id="today_val">-</div></div>
<div class="card">This Month<div class="big" id="month_val">-</div></div>
<div class="card">Last Meteor<div id="last_val">-</div></div>
</div>

<div class="top-records">
<div class="top-card">
    <h2>Longest Echo</h2>
    <div class="top-grid">
        <div class="top-item"><label>ID</label><span id="longest_id">-</span></div>
        <div class="top-item"><label>Duration</label><span id="longest_dur">-</span><span class="unit">ms</span></div>
        <div class="top-item"><label>SNR</label><span id="longest_snr">-</span><span class="unit">dB</span></div>
        <div class="top-item"><label>Size</label><span id="longest_size">~ -</span><span class="unit">mm</span></div>
        <div class="top-item"><label>Weight</label><span id="longest_weight">~ -</span><span class="unit">mg</span></div>
        <div class="top-item"><label>q (Density)</label><span id="longest_q">~ -</span><span class="unit">el/m</span></div>
        <div class="top-item"><label>LOS Speed</label><span id="longest_LOS_speed">~ -</span><span class="unit">km/s</span></div>
         <div class="top-item"><label>Peaks</label><span id="longest_peaks">-</span></div>
    </div>
    <div style="text-align:center; margin-top:15px; font-size:12px; color:#555;" id="longest_date_info"></div>
</div>
<div class="top-card">
    <h2>Strongest Echo</h2>
    <div class="top-grid">
        <div class="top-item"><label>ID</label><span id="strongest_id">-</span></div>
        <div class="top-item"><label>Duration</label><span id="strongest_dur">-</span><span class="unit">ms</span></div>
        <div class="top-item"><label>SNR</label><span id="strongest_snr">-</span><span class="unit">dB</span></div>
        <div class="top-item"><label>Size</label><span id="strongest_size">~ -</span><span class="unit">mm</span></div>
        <div class="top-item"><label>Weight</label><span id="strongest_weight">~ -</span><span class="unit">mg</span></div>
        <div class="top-item"><label>q (Density)</label><span id="strongest_q">~ -</span><span class="unit">el/m</span></div>
        <div class="top-item"><label>LOS Speed</label><span id="strongest_LOS_speed">~ -</span><span class="unit">km/s</span></div>
         <div class="top-item"><label>Peaks</label><span id="strongest_peaks">-</span></div>
    </div>
    <div style="text-align:center; margin-top:15px; font-size:12px; color:#555;" id="strongest_date_info"></div>
</div>
</div>

<div class="grid-2">
    <div class="card">
        <h3 class="chart-title" id="c24title" style="color:#00ff88;">Today (Hourly)</h3>
        <canvas id="c24"></canvas>
    </div>
    <div class="card">
        <h3 class="chart-title" id="cmtitle" style="color:#ff8800;">Month (Daily)</h3>
        <canvas id="cm"></canvas>
    </div>
</div>

<div class="card spec-card">
    <h3 class="chart-title spec-title" style="color:#3c82dc;">Yearly Meteor Shower Spectrogram</h3>
    <div class="spec-body">
        <canvas id="spectrogram"></canvas>
        <div class="shower-legend" id="showers"></div>
    </div>
    <div class="spec-legend"><span class="legend-key"></span>Grey = no data</div>
</div>

<!-- Bin detail modal -->
<div id="binModal" class="modal-overlay" style="display:none;" onclick="if(event.target===this)closeBinModal()">
    <div class="modal-box">
        <div class="modal-header">
            <span id="binModalTitle">Meteors</span>
            <button class="modal-close" onclick="closeBinModal()">&times;</button>
        </div>
        <div class="modal-body">
            <table id="binTable">
                <thead>
                    <tr>
                        <th>ID</th><th>Date (UTC)</th><th>Time</th><th>Dur. (ms)</th>
                        <th>Dopp. (Hz)</th><th>LOS Speed (km/s)</th><th>SNR (dB)</th><th>Peaks</th>
                    </tr>
                </thead>
                <tbody></tbody>
            </table>
            <div id="binEmpty" class="bin-empty">No meteors in this bin.</div>
        </div>
    </div>
</div>

<script>
let charts = {};
// Enable vertical shower marker annotations (ChartAnnotation ships via CDN)
if(typeof ChartAnnotation !== 'undefined') Chart.register(ChartAnnotation);
const monthsLabels = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

function makeChart(id, labels, data, color, title){
    return new Chart(document.getElementById(id),{
        type: 'line',
        data:{
            labels:labels,
            datasets:[{
                label:title,
                data:data,
                borderColor:color,
                backgroundColor:color+'22',
                fill:true,
                tension:0.2,
                pointRadius:2,
                borderWidth:2
            }]
        },
        options:{
            plugins:{legend:{display:false}},
            responsive:true,
            maintainAspectRatio:false,
            scales:{
                y:{ beginAtZero:true, ticks:{color:'#888'}, grid:{color:'#222'} },
                x:{ ticks:{color:'#888'}, grid:{color:'#222'} }
            }
        }
    });
}

function getHeatmapColor(val) {
    if(val === null || val === undefined) return null; // no data
    // Single blue color: minimum activity = dark, maximum activity = light.
    // Uses a smooth (sigmoid-like) curve so neighbouring intensities blend gently.
    let t = val / 100;
    t = Math.min(1, Math.max(0, t));
    // smoothstep for a softer ramp around the low/medium intensities
    t = t * t * (3 - 2 * t);
    let k = 0.18 + 0.82 * t;
    let r = Math.round(102 * k);
    let g = Math.round(160 * k);
    let b = Math.round(255 * k);
    return `rgb(${r},${g},${b})`;
}

// Bright, clearly distinct palette for meteor shower markers.
// Excludes blue (data uses a blue intensity scale) so markers never clash.
const SHOWER_COLORS = ['#ff0000','#00ff00','#ffff00','#ff00ff','#00ffff','#ff8800','#ff0088','#88ff00','#ff4400','#ff8888','#88ff88','#ffaa00'];

function renderSpectrogram(specObject) {
    if(!specObject || !specObject.matrix) return;
    const years = specObject.years || [];
    const canvas = document.getElementById('spectrogram');
    if(!canvas) return;

    // Build matrix data points (skip no-data cells)
    const data = [];
    specObject.matrix.forEach((row, rIdx) => {
        const y = rIdx;  // row index 0..N as y coordinate
        row.forEach((val, cIdx) => {
            if(val !== null && val !== undefined) {
                data.push({ x: cIdx, y: y, v: val });
            }
        });
    });

    // Build annotation lines for each meteor shower (vertical, all years).
    const annotations = {};
    const showerMeta = specObject.showers || [];
    showerMeta.forEach((sh, idx) => {
        const color = SHOWER_COLORS[idx % SHOWER_COLORS.length];
        annotations['shower_' + idx] = {
            type: 'line',
            xMin: sh.lon,
            xMax: sh.lon,
            borderColor: color,
            borderWidth: 1,
            borderDash: [],
            label: { display: false }
        };
    });

    const chartConfig = {
        type: 'matrix',
        data: {
            datasets: [{
                data: data,
                width: (ctx) => ctx.chart.chartArea ? ctx.chart.chartArea.width / 360 : 1,
                height: (ctx) => {
                    const rows = specObject.matrix.length;
                    return ctx.chart.chartArea ? ctx.chart.chartArea.height / rows : 1;
                },
                backgroundColor(ctx) {
                    const v = ctx.raw ? ctx.raw.v : null;
                    if(v === null || v === undefined) return '#333';
                    return getHeatmapColor(v);
                },
                borderRadius: 0,
                borderWidth: 0,
                hoverBackgroundColor: '#666'
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            onClick: (evt, activeEls) => {
                if(activeEls && activeEls.length && data.length) {
                    const raw = data[activeEls[0].index];
                    if(raw && raw.v !== undefined) {
                        openBinModal(raw.y, raw.x, years[raw.y]);
                    }
                }
            },
            plugins: {
                legend: { display: false },
                annotation: { annotations: annotations },
                tooltip: {
                    callbacks: {
                        title: (ctx) => {
                            const raw = ctx[0] ? ctx[0].raw : null;
                            if(!raw) return null;
                            const year = years[raw.y] !== undefined ? years[raw.y] : raw.y;
                            return year + '  ·  λsol ' + raw.x + '°';
                        },
                        label: (ctx) => {
                            const raw = ctx.raw;
                            if(!raw || raw.v === undefined) return ['No data'];
                            return ['Intensity: ' + raw.v.toFixed(1) + '%'];
                        }
                    }
                }
            },
            scales: {
                x: {
                    type: 'linear',
                    min: 0,
                    max: 360,
                    ticks: {
                        color: '#888',
                        stepSize: 30,
                        callback: (v) => v === 360 ? '360°' : v + '°'
                    },
                    grid: { color: '#222' }
                },
                y: {
                    type: 'linear',
                    min: 0,
                    max: specObject.matrix.length - 1,
                    reverse: true,  // year 0 (current year) at top
                    offset: true,   // keeps tick labels centred in each year row
                    ticks: {
                        color: '#888',
                        stepSize: 1,
                        autoSkip: false,
                        maxRotation: 0,
                        callback: (v) => {
                            const i = Math.round(v);
                            return years[i] !== undefined ? years[i] : '';
                        }
                    },
                    grid: { display: false }
                }
            }
        }
    };

    if(charts.spec) {
        charts.spec.data = chartConfig.data;
        charts.spec.config.options.scales = chartConfig.options.scales;
        charts.spec.config.options.plugins.annotation.annotations = annotations;
        charts.spec.update();
    } else {
        charts.spec = new Chart(canvas, chartConfig);
    }

    // Populate the shower legend on the right (one row per shower, top to bottom)
    const legendEl = document.getElementById('showers');
    if(legendEl) {
        legendEl.innerHTML = '';
        showerMeta.forEach((sh, idx) => {
            const color = SHOWER_COLORS[idx % SHOWER_COLORS.length];
            const row = document.createElement('div');
            row.className = 'legend-row';
            const swatch = document.createElement('span');
            swatch.className = 'legend-swatch';
            swatch.style.background = color;
            const txt = document.createElement('span');
            txt.innerText = sh.name + ' (' + sh.lon + '°)';
            row.appendChild(swatch);
            row.appendChild(txt);
            legendEl.appendChild(row);
        });
    }
}

// ---- Bin detail modal (click on a spectrogram cell) ----
function openBinModal(rowIdx, colIdx, year){
    const modal = document.getElementById('binModal');
    const title = document.getElementById('binModalTitle');
    const tbody = document.querySelector('#binTable tbody');
    const empty = document.getElementById('binEmpty');
    title.innerText = 'Meteors  ·  ' + year + '  ·  λsol ' + colIdx + '°';
    tbody.innerHTML = '';
    empty.style.display = 'none';
    modal.style.display = 'flex';

    fetch('/api/bin?r=' + rowIdx + '&c=' + colIdx)
        .then(r => r.json())
        .then(d => {
            const meteors = (d && d.meteors) ? d.meteors : [];
            if(!meteors.length){
                title.innerText = 'Meteors  ·  ' + year + '  ·  λsol ' + colIdx + '°  ·  0 records';
                empty.style.display = 'block';
                return;
            }
            // Date range + record count from the records themselves.
            const dates = meteors.map(m => m.date).filter(Boolean).sort();
            let dateInfo = '';
            if(dates.length){
                const first = dates[0];
                const last = dates[dates.length - 1];
                dateInfo = '  ·  ' + first + (last && last !== first ? ' → ' + last : '');
            }
            title.innerText = 'Meteors  ·  ' + year + '  ·  λsol ' + colIdx + '°  ·  ' + meteors.length + ' records' + dateInfo;
            meteors.forEach(m => {
                const tr = document.createElement('tr');
                const dateTxt = document.createElement('td');
                dateTxt.innerText = m.date || '-';
                dateTxt.setAttribute('title', m.time || '');
                const tds = [
                    m.id,
                    dateTxt,
                    m.time || '-',
                    m.lasting_ms !== undefined ? Math.round(m.lasting_ms) : '-',
                    m.freq_shift !== undefined ? m.freq_shift : '-',
                    m.LOS_speed !== undefined && m.LOS_speed !== null
                        ? Number(m.LOS_speed).toFixed(3)
                        : '-',
                    m.snr !== undefined ? m.snr : '-',
                    m.peaks_count !== undefined ? m.peaks_count : '-'
                ];
                tds.forEach(val => {
                    const td = document.createElement('td');
                    if(val && val.nodeType) td.appendChild(val);
                    else td.innerText = val;
                    tr.appendChild(td);
                });
                tbody.appendChild(tr);
            });
        })
        .catch(() => { empty.innerText = 'Error loading bin data'; empty.style.display = 'block'; });
}

function closeBinModal(){
    document.getElementById('binModal').style.display = 'none';
}

function update(){
    fetch('/api/data').then(r=>r.json()).then(d=>{
        if(!d) return;

        // Chart title date info (UTC): daily graph = day number, monthly graph = month name.
        const shortMonths = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
        const fullMonths = ['January','February','March','April','May','June','July','August','September','October','November','December'];
        const now = new Date();
        const monIdx = now.getUTCMonth();
        document.getElementById('c24title').innerText = shortMonths[monIdx] + ' ' + now.getUTCDate() + ' · Hourly';
        document.getElementById('cmtitle').innerText = fullMonths[monIdx] + ' · Daily';

        document.getElementById('last_hour_val').innerText = d.stats.last_hour;
        document.getElementById('today_val').innerText = d.stats.today;
        document.getElementById('month_val').innerText = d.stats.month;
        document.getElementById('last_val').innerText = d.stats.last_time + " (" + d.stats.last_dur + "s)";

        function updateTopMeteor(prefix, top) {
            if(!top || !top.id) return;
            document.getElementById(prefix + '_id').innerText = top.id;
            document.getElementById(prefix + '_dur').innerText = top.duration;
            document.getElementById(prefix + '_snr').innerText = top.snr ?? "-";
            document.getElementById(prefix + '_size').innerText = "~ " + top.size;
            document.getElementById(prefix + '_weight').innerText = "~ " + top.weight;
            document.getElementById(prefix + '_q').innerText = "~ " + top.q;
            document.getElementById(prefix + '_LOS_speed').innerText =
                top.LOS_speed !== null && top.LOS_speed !== undefined
                    ? "~ " + Number(top.LOS_speed).toFixed(3)
                    : "~ -";
            document.getElementById(prefix + '_peaks').innerText =
                top.peaks !== null && top.peaks !== undefined ? top.peaks : "-";
            document.getElementById(prefix + '_date_info').innerText = top.date ? ("Detected on " + top.date + " at " + top.time + " UTC") : "";
        }
        updateTopMeteor('longest', d.top_meteors.longest);
        updateTopMeteor('strongest', d.top_meteors.strongest);

        if(!charts.c24) charts.c24=makeChart('c24', d.charts.h24.labels, d.charts.h24.data, '#00ff88', 'Today (Hourly)');
        else { charts.c24.data.labels=d.charts.h24.labels; charts.c24.data.datasets[0].data=d.charts.h24.data; charts.c24.update(); }

        if(!charts.cm) charts.cm=makeChart('cm', d.charts.month.labels, d.charts.month.data, '#ff8800', 'Month (Daily)');
        else { charts.cm.data.labels=d.charts.month.labels; charts.cm.data.datasets[0].data=d.charts.month.data; charts.cm.update(); }
    });
}

// Spectrogram refreshes only every 15 minutes (matching the backend cron),
// so it always reflects the latest newly loaded records.
function updateSpectrogram(){
    fetch('/api/data').then(r=>r.json()).then(d=>{
        if(d && d.spectrogram_data && d.spectrogram_data.matrix) {
            renderSpectrogram(d.spectrogram_data);
        }
    });
}

// Refresh intervals:
//  - update() runs every 60s (hourly/monthly charts & stats).
//  - updateSpectrogram() runs every 15 min, right after the backend cron pulls
//    the latest records, so the spectrogram always shows the newest data.
setInterval(update, 60000);
update();

setInterval(updateSpectrogram, 15 * 60 * 1000);
// Fire the first spectrogram refresh shortly after page load so we never show stale data.
setTimeout(updateSpectrogram, 1000);
</script>
</body>
</html>
""")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Meteor radar dashboard")
    parser.add_argument("--rebuild-top-records", action="store_true", help="rebuild derived top-meteor histories")
    args = parser.parse_args()

    if args.rebuild_top_records:
        with sqlite3.connect(DB_PATH, timeout=30) as connection:
            connection.row_factory = sqlite3.Row
            cursor = connection.cursor()
            cursor.execute("PRAGMA busy_timeout = 5000")
            recalculate_los_speed(cursor)
            init_top_meteor_records(cursor)
            normalize_utc_time_precision(cursor)
            rebuild_top_meteor_records(cursor)
            cursor.execute("""
                INSERT INTO dashboard_metadata (key, value)
                VALUES ('top_record_model_version', ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """, (TOP_RECORD_MODEL_VERSION,))
        logger.info("[TOP] Top-meteor histories rebuilt.")
    else:
        update_dashboard_state()
        start_scheduler()
        app.run(host="0.0.0.0", port=5000)