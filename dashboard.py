import sqlite3
import os
import datetime
import calendar
import argparse
import math
import logging
import threading
import copy
from functools import lru_cache
from logging import StreamHandler
from collections import defaultdict

from flask import Flask, render_template_string, jsonify, request
from astropy.time import Time
from astropy.coordinates import GeocentricTrueEcliptic, get_sun
from apscheduler.schedulers.background import BackgroundScheduler

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "hlohovec.sqlite3")

logger = logging.getLogger("meteor_dashboard")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    handler = StreamHandler()
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s: %(message)s"))
    logger.addHandler(handler)

# Public API state. Updates are assembled locally and published under state_lock.
state = {
    "stats": {"last_hour": 0, "today": 0, "month": 0, "last_time": "-", "last_dur": "-"},
    "top_meteors": {"longest": {}, "strongest": {}},
    "charts": {
        "h24": {"labels": [f"{hour:02d}" for hour in range(24)], "data": [0] * 24},
        "month": {"labels": [f"{day:02d}" for day in range(1, 31)], "data": [0] * 30},
    },
    "spectrogram_data": {
        "matrix": [[None] * 360 for _ in range(5)],
        "counts": [[0] * 360 for _ in range(5)],
        "years": [],
        "showers": [],
    },
}
state_lock = threading.RLock()

# In-memory event cache, always kept in ascending database ID order.
memory_rows = []
last_processed_id = 0
last_memory_cutoff_date = None
spectrogram_initialized = False
_bin_details = [[None] * 360 for _ in range(5)]
_bin_years = []
bin_details_lock = threading.RLock()
scheduler = None

LEGACY_BLOCKED_EVENT_IDS = {534}
MAX_CAPTURE_MS = 50_000
NON_METEOR_LOW_PEAK_RATIO = 0.20
SPECTROGRAM_YEARS = 5
SOLAR_LONGITUDE_BINS = 360
MEMORY_RETENTION_DAYS = (SPECTROGRAM_YEARS + 1) * 366
GRAVES_FREQUENCY_HZ = 143_050_000
SPEED_OF_LIGHT_M_S = 299_792_458
ELECTRON_CLASSICAL_RADIUS_M = 2.817_940_3262e-15
TRAIL_DIFFUSION_COEFFICIENT_M2_S = 2.0
TOP_RECORD_MODEL_VERSION = "7"
LOS_SPEED_MIGRATION_VERSION = "1"
RADIAL_WIND_MIGRATION_VERSION = "1"
TIMESTAMP_MIGRATION_VERSION = "1"
_solar_longitude_fallback_warned = False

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


def connect_database():
    """Open a configured SQLite connection for dashboard reads and migrations."""
    connection = sqlite3.connect(DB_PATH, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def _table_columns(cur, table_name):
    cur.execute(f"PRAGMA table_info({table_name})")
    return {row[1] for row in cur.fetchall()}


def _ensure_column(cur, table_name, column_name, column_type):
    if column_name not in _table_columns(cur, table_name):
        cur.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}")
        logger.info("[DB] Added column %s.%s", table_name, column_name)


def _get_metadata(cur, key):
    cur.execute("SELECT value FROM dashboard_metadata WHERE key = ?", (key,))
    row = cur.fetchone()
    return row[0] if row else None


def _set_metadata(cur, key, value):
    cur.execute(
        """INSERT INTO dashboard_metadata (key, value) VALUES (?, ?)
           ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
        (key, str(value)),
    )


def recalculate_los_speed(cur):
    """Recalculate legacy Doppler-derived LOS speed; run only as a versioned migration."""
    columns = _table_columns(cur, "automatic_data")
    if "LOS_speed" not in columns:
        cur.execute("ALTER TABLE automatic_data ADD COLUMN LOS_speed REAL")
    if "freq_shift" not in columns:
        logger.warning("[DB] Cannot migrate LOS_speed: automatic_data.freq_shift is missing.")
        return 0

    cur.execute(
        """UPDATE automatic_data
           SET LOS_speed = ROUND(
               CAST(freq_shift AS REAL) * ? / (2.0 * ? * 1000.0), 3
           )
           WHERE freq_shift IS NOT NULL""",
        (SPEED_OF_LIGHT_M_S, GRAVES_FREQUENCY_HZ),
    )
    return cur.rowcount


def _row_value(row, key, default=0):
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        value = row.get(key, default) if isinstance(row, dict) else default
    return default if value is None else value


def is_probable_meteor_row(row):
    """Reject obvious capture artifacts without imposing an arbitrary speed cut."""
    try:
        lasting_ms = int(_row_value(row, "lasting_ms", 0))
        peaks_count = int(_row_value(row, "peaks_count", 0))
        lasting_scans = int(_row_value(row, "lasting_scans", 0))
    except (TypeError, ValueError, OverflowError):
        return False

    speed = _row_value(row, "LOS_speed", None)
    if speed is not None:
        try:
            speed = abs(float(speed))
            if not math.isfinite(speed):
                speed = None
        except (TypeError, ValueError, OverflowError):
            speed = None

    peak_ratio = peaks_count / lasting_scans if lasting_scans > 0 else 0.0
    if lasting_ms <= 0 or lasting_ms >= MAX_CAPTURE_MS:
        return False

    if lasting_ms >= 10_000:
        if peaks_count <= 0:
            return False
        if lasting_scans > 0 and peak_ratio < NON_METEOR_LOW_PEAK_RATIO:
            return False
    return True


def init_top_meteor_records(cur):
    """Create and migrate persistent histories for longest and strongest echoes."""
    cur.execute(
        """CREATE TABLE IF NOT EXISTS top_meteor_records (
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
            radial_wind_ms REAL,
            peaks_count INTEGER,
            recorded_at TEXT NOT NULL
        )"""
    )
    cur.execute(
        """CREATE TABLE IF NOT EXISTS strongest_echo_records (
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
            radial_wind_ms REAL,
            peaks_count INTEGER,
            recorded_at TEXT NOT NULL
        )"""
    )

    for table_name in ("top_meteor_records", "strongest_echo_records"):
        _ensure_column(cur, table_name, "LOS_speed", "REAL")
        _ensure_column(cur, table_name, "radial_wind_ms", "REAL")
        _ensure_column(cur, table_name, "peaks_count", "INTEGER")

    cur.execute(
        """CREATE TABLE IF NOT EXISTS dashboard_metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )"""
    )
    cur.execute(
        """CREATE TABLE IF NOT EXISTS blocked_events (
            source_event_id INTEGER PRIMARY KEY,
            reason TEXT NOT NULL,
            blocked_at TEXT NOT NULL
        )"""
    )
    now_utc = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    for event_id in LEGACY_BLOCKED_EVENT_IDS:
        cur.execute(
            """INSERT OR IGNORE INTO blocked_events (source_event_id, reason, blocked_at)
               VALUES (?, 'Known artifact migrated from dashboard configuration', ?)""",
            (event_id, now_utc),
        )


def normalize_utc_time_precision(cur):
    """Normalize legacy second-only timestamps across all derived record tables."""
    updated = {}
    for table_name in ("automatic_data", "top_meteor_records", "strongest_echo_records"):
        cur.execute(
            f"UPDATE {table_name} SET utc_time = utc_time || '.000' WHERE length(utc_time) = 8"
        )
        updated[table_name] = cur.rowcount
    total = sum(updated.values())
    if total:
        logger.info(
            "[DB] Normalized timestamp precision: %d event rows, %d longest records, %d strongest records.",
            updated["automatic_data"], updated["top_meteor_records"], updated["strongest_echo_records"],
        )
    return total


def migrate_database(cur):
    """Run inexpensive schema checks and one-time data migrations before dashboard queries."""
    if not _table_columns(cur, "automatic_data"):
        raise RuntimeError("SQLite table automatic_data does not exist; start collector.py first.")

    # These columns are part of the current collector/dashboard data contract.
    for column_name, column_type in (
        ("freq_shift", "INTEGER"),
        ("lasting_scans", "INTEGER NOT NULL DEFAULT 0"),
        ("peaks_count", "INTEGER NOT NULL DEFAULT 0"),
        ("max_snr", "REAL"),
        ("LOS_speed", "REAL"),
        ("radial_wind_ms", "REAL"),
    ):
        _ensure_column(cur, "automatic_data", column_name, column_type)

    init_top_meteor_records(cur)

    if _get_metadata(cur, "los_speed_migration_version") != LOS_SPEED_MIGRATION_VERSION:
        updated = recalculate_los_speed(cur)
        _set_metadata(cur, "los_speed_migration_version", LOS_SPEED_MIGRATION_VERSION)
        logger.info("[DB] One-time LOS_speed migration updated %d rows.", updated)

    if _get_metadata(cur, "radial_wind_migration_version") != RADIAL_WIND_MIGRATION_VERSION:
        cur.execute(
            """UPDATE automatic_data
               SET radial_wind_ms = ROUND(
                   CAST(freq_shift AS REAL) * ? / (2.0 * ?), 2
               )
               WHERE freq_shift IS NOT NULL AND radial_wind_ms IS NULL""",
            (SPEED_OF_LIGHT_M_S, GRAVES_FREQUENCY_HZ),
        )
        backfilled = cur.rowcount
        for table_name in ("top_meteor_records", "strongest_echo_records"):
            cur.execute(
                f"""UPDATE {table_name}
                    SET radial_wind_ms = (
                        SELECT a.radial_wind_ms FROM automatic_data AS a
                        WHERE a.id = {table_name}.source_event_id
                    )
                    WHERE radial_wind_ms IS NULL"""
            )
        _set_metadata(cur, "radial_wind_migration_version", RADIAL_WIND_MIGRATION_VERSION)
        logger.info("[DB] One-time radial_wind_ms migration backfilled %d source events.", backfilled)

    if _get_metadata(cur, "timestamp_precision_migration_version") != TIMESTAMP_MIGRATION_VERSION:
        normalize_utc_time_precision(cur)
        _set_metadata(cur, "timestamp_precision_migration_version", TIMESTAMP_MIGRATION_VERSION)


def get_blocked_event_ids(cur):
    cur.execute("SELECT source_event_id FROM blocked_events")
    return {int(row[0]) for row in cur.fetchall()}


def calculate_top_meteor_values(row):
    """Calculate score and physical estimates for one filtered meteor row."""
    lasting_ms = int(_row_value(row, "lasting_ms", 0))
    duration_s = lasting_ms / 1000.0
    max_snr = _row_value(row, "max_snr", None)

    if max_snr is not None and float(max_snr) > 0 and duration_s > 0:
        event_score = duration_s * (10 ** (float(max_snr) / 10.0))
    else:
        event_score = duration_s

    wavelength_m = SPEED_OF_LIGHT_M_S / GRAVES_FREQUENCY_HZ
    q_el_per_m = (
        (4 * math.pi ** 2 * TRAIL_DIFFUSION_COEFFICIENT_M2_S * duration_s)
        / (wavelength_m ** 2 * ELECTRON_CLASSICAL_RADIUS_M)
        if duration_s > 0 else 0.0
    )
    return {
        "lasting_ms": lasting_ms,
        "max_snr": float(max_snr) if max_snr is not None else None,
        "event_score": event_score,
        "size_mm": (duration_s ** (1 / 3)) * 2.5 if duration_s > 0 else 0.0,
        "weight_mg": duration_s * 15,
        "q_el_per_m": q_el_per_m,
    }


def insert_meteor_record(cur, table_name, row, values):
    """Insert a record into one of the two fixed persistent ranking tables."""
    if table_name not in {"top_meteor_records", "strongest_echo_records"}:
        raise ValueError(f"Unsupported meteor record table: {table_name}")
    recorded_at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    cur.execute(
        f"""INSERT OR IGNORE INTO {table_name} (
            source_event_id, utc_date, utc_time, lasting_ms, max_snr,
            event_score, size_mm, weight_mg, q_el_per_m,
            LOS_speed, radial_wind_ms, peaks_count, recorded_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            int(row["id"]), row["utc_date"], row["utc_time"], values["lasting_ms"],
            values["max_snr"], values["event_score"], values["size_mm"],
            values["weight_mg"], values["q_el_per_m"],
            _row_value(row, "LOS_speed", None),
            _row_value(row, "radial_wind_ms", None),
            int(_row_value(row, "peaks_count", 0)), recorded_at,
        ),
    )


def rebuild_top_meteor_records(cur):
    """Rebuild all-time duration and SNR-weighted record histories."""
    cur.execute("DELETE FROM top_meteor_records")
    cur.execute("DELETE FROM strongest_echo_records")
    read_cur = cur.connection.cursor()
    read_cur.execute(
        """SELECT id, utc_date, utc_time, lasting_ms, max_snr, peaks_count,
                  lasting_scans, freq_shift, LOS_speed, radial_wind_ms
           FROM automatic_data
           WHERE event_status = 'Fall' AND lasting_ms < ?
           ORDER BY id ASC""",
        (MAX_CAPTURE_MS,),
    )

    blocked_event_ids = get_blocked_event_ids(cur)
    longest_duration = None
    strongest_score = None
    longest_inserted = 0
    strongest_inserted = 0
    while True:
        batch = read_cur.fetchmany(1000)
        if not batch:
            break
        for row in batch:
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
    read_cur.close()

    logger.info(
        "[TOP] Rebuilt %d longest and %d strongest meteor records.",
        longest_inserted, strongest_inserted,
    )


def ensure_top_meteor_records(cur):
    """Rebuild derived rankings only when the ranking model version changes."""
    current = _get_metadata(cur, "top_record_model_version")
    if current == TOP_RECORD_MODEL_VERSION:
        return
    rebuild_top_meteor_records(cur)
    _set_metadata(cur, "top_record_model_version", TOP_RECORD_MODEL_VERSION)


def update_top_meteor_records(cur, rows, blocked_event_ids=None):
    """Append new duration and SNR-weighted all-time records."""
    cur.execute("SELECT lasting_ms FROM top_meteor_records ORDER BY id DESC LIMIT 1")
    current_longest = cur.fetchone()
    longest_duration = int(current_longest[0]) if current_longest else None

    cur.execute("SELECT event_score FROM strongest_echo_records ORDER BY id DESC LIMIT 1")
    current_strongest = cur.fetchone()
    strongest_score = float(current_strongest[0]) if current_strongest else None

    blocked_event_ids = blocked_event_ids if blocked_event_ids is not None else set()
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
    if table_name not in {"top_meteor_records", "strongest_echo_records"}:
        raise ValueError(f"Unsupported meteor record table: {table_name}")
    cur.execute(
        f"""SELECT source_event_id, utc_date, utc_time, lasting_ms, max_snr,
                   size_mm, weight_mg, q_el_per_m, LOS_speed, radial_wind_ms, peaks_count
            FROM {table_name}
            ORDER BY id DESC LIMIT 1"""
    )
    row = cur.fetchone()
    if not row:
        return {}
    return {
        "id": row["source_event_id"],
        "duration": row["lasting_ms"],
        "snr": round(row["max_snr"], 2) if row["max_snr"] is not None else None,
        "size": round(row["size_mm"], 2),
        "weight": round(row["weight_mg"], 2),
        "q": f"{row['q_el_per_m']:.2e}",
        "LOS_speed": round(float(row["LOS_speed"]), 3) if row["LOS_speed"] is not None else None,
        "radial_wind_ms": round(float(row["radial_wind_ms"]), 2)
        if row["radial_wind_ms"] is not None else None,
        "peaks": int(row["peaks_count"]) if row["peaks_count"] is not None else 0,
        "date": row["utc_date"],
        "time": row["utc_time"],
    }


def _approximate_solar_longitude(utc_datetime):
    """Approximate solar longitude used only when Astropy conversion fails."""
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
    """Compute geocentric true-ecliptic solar longitude in degrees [0, 360)."""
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


@lru_cache(maxsize=4096)
def _solar_longitude_for_date(date_string):
    """Cache the expensive Astropy transform once per unique UTC calendar date."""
    utc_date = datetime.datetime.strptime(date_string, "%Y-%m-%d")
    return _solar_longitude(utc_date)


def _parse_utc_event_datetime(row):
    """Parse an event's stored UTC date/time into a naive UTC datetime."""
    date_text = str(row["utc_date"])
    time_text = str(row["utc_time"] or "00:00:00")
    timestamp_text = f"{date_text} {time_text}"
    try:
        return datetime.datetime.strptime(timestamp_text, "%Y-%m-%d %H:%M:%S.%f")
    except ValueError:
        return datetime.datetime.strptime(timestamp_text, "%Y-%m-%d %H:%M:%S")


@lru_cache(maxsize=32)
def _march_equinox_utc(year):
    """Find the UTC instant when apparent geocentric solar longitude wraps through 0°.

    The search is performed once per calendar year and cached. Between 18 and
    23 March the solar longitude is >180° before the equinox and <180° after it,
    so bisection provides a stable boundary without assuming a fixed calendar day.
    """
    lower = datetime.datetime(int(year), 3, 18, 0, 0, 0)
    upper = datetime.datetime(int(year), 3, 23, 0, 0, 0)

    lower_longitude = _solar_longitude(lower)
    upper_longitude = _solar_longitude(upper)
    if not (lower_longitude > 180.0 and upper_longitude < 180.0):
        # Defensive fallback; normal Astropy and the built-in approximation both
        # cross 0° inside this interval for modern observing years.
        logger.warning(
            "Could not bracket the March equinox for %d; using 20 March 12:00 UTC.",
            year,
        )
        return datetime.datetime(int(year), 3, 20, 12, 0, 0)

    for _ in range(24):
        midpoint = lower + (upper - lower) / 2
        if _solar_longitude(midpoint) > 180.0:
            lower = midpoint
        else:
            upper = midpoint
    return upper


def _solar_year_start_year(event_datetime):
    """Return the starting calendar year of the March-equinox-to-equinox year."""
    equinox = _march_equinox_utc(event_datetime.year)
    return event_datetime.year if event_datetime >= equinox else event_datetime.year - 1


def _solar_year_label(start_year):
    """Format a solar year such as 2026/27."""
    return f"{start_year}/{(start_year + 1) % 100:02d}"


def calculate_fft_and_spectrogram(rows_fall):
    """Build five March-equinox solar years of solar-longitude activity."""
    try:
        dated_rows = []
        for row in rows_fall:
            try:
                event_datetime = _parse_utc_event_datetime(row)
                solar_year_start = _solar_year_start_year(event_datetime)
            except (TypeError, ValueError, KeyError):
                continue
            dated_rows.append((row, event_datetime, solar_year_start))

        # Keep the current solar year visible even if it has no events yet.
        now_utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        current_solar_year = _solar_year_start_year(now_utc)
        latest_solar_year = max(
            [current_solar_year] + [item[2] for item in dated_rows]
        )
        solar_year_starts = [
            latest_solar_year - offset for offset in range(SPECTROGRAM_YEARS)
        ]
        year_index = {
            start_year: index for index, start_year in enumerate(solar_year_starts)
        }
        year_labels = [_solar_year_label(year) for year in solar_year_starts]

        count_matrix = [
            [0] * SOLAR_LONGITUDE_BINS for _ in range(SPECTROGRAM_YEARS)
        ]
        bin_meteors = [
            [[] for _ in range(SOLAR_LONGITUDE_BINS)]
            for _ in range(SPECTROGRAM_YEARS)
        ]

        for row, event_datetime, solar_year_start in dated_rows:
            row_idx = year_index.get(solar_year_start)
            if row_idx is None:
                continue

            # Preserve the existing once-per-UTC-day cache for normal dates.
            # On the equinox date itself, use the actual event time so events
            # before and after the boundary are assigned to the correct solar bin.
            equinox = _march_equinox_utc(event_datetime.year)
            if event_datetime.date() == equinox.date():
                longitude = _solar_longitude(event_datetime)
            else:
                longitude = _solar_longitude_for_date(event_datetime.strftime("%Y-%m-%d"))

            col_idx = int(longitude) % SOLAR_LONGITUDE_BINS
            count_matrix[row_idx][col_idx] += 1
            bin_meteors[row_idx][col_idx].append({
                "id": row["id"],
                "date": row["utc_date"],
                "time": row["utc_time"],
                "lasting_ms": float(row["lasting_ms"]),
                "peaks_count": row["peaks_count"],
                "freq_shift": row["freq_shift"],
                "LOS_speed": row["LOS_speed"],
                "radial_wind_ms": row["radial_wind_ms"],
                "snr": row["max_snr"],
            })

        max_count = max(
            (value for year_row in count_matrix for value in year_row),
            default=0,
        )
        if max_count > 0:
            max_sqrt = math.sqrt(max_count)
            normalized = [
                [
                    round((math.sqrt(value) / max_sqrt) * 100.0, 1) if value else None
                    for value in year_row
                ]
                for year_row in count_matrix
            ]
        else:
            normalized = [
                [None] * SOLAR_LONGITUDE_BINS
                for _ in range(SPECTROGRAM_YEARS)
            ]

        new_spectrogram_data = {
            "matrix": normalized,
            "counts": count_matrix,
            "years": year_labels,
            "showers": [
                {"name": name, "lon": longitude}
                for name, longitude in NORTHERN_SHOWERS
            ],
        }
        new_bin_details = [
            [
                {
                    "year": year_labels[row_idx],
                    "lon": float(col_idx),
                    "count": len(bin_meteors[row_idx][col_idx]),
                    "meteors": bin_meteors[row_idx][col_idx],
                } if bin_meteors[row_idx][col_idx] else None
                for col_idx in range(SOLAR_LONGITUDE_BINS)
            ]
            for row_idx in range(SPECTROGRAM_YEARS)
        ]

        with state_lock:
            state["spectrogram_data"] = new_spectrogram_data
        global _bin_details, _bin_years, spectrogram_initialized
        with bin_details_lock:
            _bin_details = new_bin_details
            _bin_years = year_labels
        spectrogram_initialized = True
        return True
    except Exception:
        logger.exception("Spectrogram calculation failed")
        return False

def _calculate_dashboard_summaries(rows, now):
    """Calculate counters and chart series in one pass over the retained event cache."""
    today = now.strftime("%Y-%m-%d")
    month = now.strftime("%Y-%m")
    current_hour = now.strftime("%H")

    today_count = 0
    current_hour_count = 0
    month_count = 0
    hourly_counts = defaultdict(int)
    daily_counts = defaultdict(int)

    for row in rows:
        event_date = row["utc_date"]
        if event_date == today:
            today_count += 1
            event_hour = row["utc_time"][:2]
            hourly_counts[event_hour] += 1
            if event_hour == current_hour:
                current_hour_count += 1
        if event_date.startswith(month):
            month_count += 1
            daily_counts[event_date[8:10]] += 1

    last_day = calendar.monthrange(now.year, now.month)[1]
    return {
        "stats": {
            "last_hour": current_hour_count,
            "today": today_count,
            "month": month_count,
            "last_time": rows[-1]["utc_time"] if rows else "-",
            "last_dur": round(rows[-1]["lasting_ms"] / 1000, 2) if rows else "-",
        },
        "h24": {
            "labels": [f"{hour:02d}" for hour in range(24)],
            "data": [hourly_counts.get(f"{hour:02d}", 0) for hour in range(24)],
        },
        "month": {
            "labels": [f"{day:02d}" for day in range(1, last_day + 1)],
            "data": [daily_counts.get(f"{day:02d}", 0) for day in range(1, last_day + 1)],
        },
    }


def update_dashboard_state():
    """Load new SQLite events, update records and publish the dashboard cache."""
    global memory_rows, last_processed_id, last_memory_cutoff_date, spectrogram_initialized
    logger.info("[CRON] Checking and loading latest records from SQLite...")
    if not os.path.exists(DB_PATH):
        logger.warning("Database %s does not exist.", DB_PATH)
        return

    connection = None
    try:
        connection = connect_database()
        cur = connection.cursor()
        migrate_database(cur)
        ensure_top_meteor_records(cur)
        connection.commit()

        blocked_event_ids = get_blocked_event_ids(cur)
        cutoff_date = (
            datetime.datetime.now(datetime.timezone.utc).date()
            - datetime.timedelta(days=MEMORY_RETENTION_DAYS)
        ).isoformat()

        selected_columns = (
            "id, utc_date, utc_time, lasting_ms, peaks_count, lasting_scans, "
            "freq_shift, max_snr, LOS_speed, radial_wind_ms"
        )
        read_cur = connection.cursor()
        read_cur.execute(
            f"""SELECT {selected_columns}
                FROM automatic_data
                WHERE id > ? AND event_status = 'Fall'
                  AND lasting_ms < ? AND utc_date >= ?
                ORDER BY id ASC""",
            (last_processed_id, MAX_CAPTURE_MS, cutoff_date),
        )

        fetched_count = 0
        accepted_count = 0
        while True:
            batch = read_cur.fetchmany(1000)
            if not batch:
                break
            fetched_count += len(batch)
            filtered_batch = [
                row for row in batch
                if int(row["id"]) not in blocked_event_ids and is_probable_meteor_row(row)
            ]
            if filtered_batch:
                memory_rows.extend(filtered_batch)
                update_top_meteor_records(cur, filtered_batch, blocked_event_ids)
                accepted_count += len(filtered_batch)
        read_cur.close()

        cur.execute("SELECT COALESCE(MAX(id), 0) FROM automatic_data")
        database_last_id = int(cur.fetchone()[0])
        if accepted_count:
            connection.commit()
            logger.info(
                "[CRON] Read %d row(s), accepted %d new meteor(s).",
                fetched_count, accepted_count,
            )
        else:
            logger.info("[CRON] No new valid meteor records (checked %d row(s)).", fetched_count)

        last_processed_id = database_last_id

        trimmed_count = 0
        if last_memory_cutoff_date != cutoff_date:
            previous_count = len(memory_rows)
            memory_rows = [row for row in memory_rows if row["utc_date"] >= cutoff_date]
            trimmed_count = previous_count - len(memory_rows)
            last_memory_cutoff_date = cutoff_date
            if trimmed_count:
                logger.info(
                    "[CACHE] Removed %d event(s) outside the %d-day retention window.",
                    trimmed_count, MEMORY_RETENTION_DAYS,
                )

        top_data = {
            "longest": get_current_top_meteor(cur, "top_meteor_records"),
            "strongest": get_current_top_meteor(cur, "strongest_echo_records"),
        }
        connection.commit()

        if accepted_count or trimmed_count or not spectrogram_initialized:
            # Keep the dirty state when a calculation fails so the next refresh retries.
            spectrogram_initialized = False
            calculate_fft_and_spectrogram(memory_rows)

        now = datetime.datetime.now(datetime.timezone.utc)
        summaries = _calculate_dashboard_summaries(memory_rows, now)
        with state_lock:
            state["stats"] = summaries["stats"]
            state["top_meteors"] = top_data
            state["charts"]["h24"] = summaries["h24"]
            state["charts"]["month"] = summaries["month"]

        logger.info(
            "[CRON] Dashboard state updated. Cached events: %d; last DB ID: %d.",
            len(memory_rows), last_processed_id,
        )
    except Exception:
        logger.exception("Dashboard state update failed")
    finally:
        if connection is not None:
            connection.close()


def start_scheduler():
    global scheduler
    if scheduler and scheduler.running:
        return scheduler
    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        update_dashboard_state,
        trigger="cron",
        minute="0,15,30,45",
        id="dashboard_refresh",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
        replace_existing=True,
    )
    scheduler.start()
    return scheduler


@app.route("/api/data")
def api():
    with state_lock:
        snapshot = copy.deepcopy(state)
    response = jsonify(snapshot)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/bin")
def api_bin():
    try:
        row_index = int(request.args.get("r", -1))
        column_index = int(request.args.get("c", -1))
    except (TypeError, ValueError):
        return jsonify({"error": "bad params"}), 400

    if not 0 <= row_index < SPECTROGRAM_YEARS or not 0 <= column_index < SOLAR_LONGITUDE_BINS:
        return jsonify({"error": "out of range"}), 400

    with bin_details_lock:
        year = _bin_years[row_index] if row_index < len(_bin_years) else row_index
        entry = _bin_details[row_index][column_index]
        result = copy.deepcopy(entry) if entry is not None else {
            "year": year, "lon": float(column_index), "count": 0, "meteors": []
        }
    response = jsonify(result)
    response.headers["Cache-Control"] = "no-store"
    return response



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
.spec-legend .legend-key { display:inline-block; width:12px; height:12px; background:#151a1f; border:1px solid #46515a; vertical-align:middle; margin-right:4px; }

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

/* Fullscreen controls */
#fullscreen-btn {
    position: fixed;
    top: 10px;
    right: 10px;
    z-index: 20000;
    width: 42px;
    height: 42px;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 0;
    color: #fff;
    background: rgba(21, 26, 31, 0.88);
    border: 1px solid #46515a;
    border-radius: 6px;
    cursor: pointer;
    box-shadow: 0 2px 8px rgba(0,0,0,.35);
}
#fullscreen-btn:hover {
    background: #009bc5;
    border-color: #00bde8;
}
#fullscreen-btn svg {
    display: block;
    width: 23px;
    height: 23px;
    fill: none;
    stroke: currentColor;
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
}

html.dashboard-fallback,
html.dashboard-fallback body {
    width: 100%;
    height: 100%;
    overflow: hidden;
}

html.dashboard-fallback body {
    position: fixed;
    inset: 0;
    overflow-y: auto;
    overscroll-behavior: contain;
    padding-top: max(15px, env(safe-area-inset-top));
    padding-right: max(15px, env(safe-area-inset-right));
    padding-bottom: max(15px, env(safe-area-inset-bottom));
    padding-left: max(15px, env(safe-area-inset-left));
    box-sizing: border-box;
    z-index: 15000;
}

html:fullscreen,
html:fullscreen body {
    width: 100%;
    height: 100%;
    background: #0b0f12;
}

@media (max-width: 768px) {
    #fullscreen-btn {
        top: max(10px, env(safe-area-inset-top));
        right: max(10px, env(safe-area-inset-right));
    }
}

</style>
</head>
<body>

<h1>Meteor Radar Hlohovec</h1>
<div class="station-info">Antenna: 3-element Yagi | Azimuth: 260° | Elevation: 0° | RTL-SDR Blog V4 | GRAVES 143.050 MHz</div>
<button id="fullscreen-btn" type="button"
        onclick="toggleDashboardFullscreen()"
        aria-label="Celá obrazovka" title="Celá obrazovka">
    <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M8 3H5a2 2 0 0 0-2 2v3M16 3h3a2 2 0 0 1 2 2v3M21 16v3a2 2 0 0 1-2 2h-3M8 21H5a2 2 0 0 1-2-2v-3"/>
    </svg>
</button>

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
        <div class="top-item"><label>Radial Wind</label><span id="longest_radial_wind_ms">~ -</span><span class="unit">m/s</span></div>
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
        <div class="top-item"><label>Radial Wind</label><span id="strongest_radial_wind_ms">~ -</span><span class="unit">m/s</span></div>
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
    <div class="spec-legend"><span class="legend-key"></span>Background colour = no data</div>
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
                        <th>Dopp. (Hz)</th><th>Radial Wind (m/s)</th><th>LOS Speed (km/s)</th><th>SNR (dB)</th><th>Peaks</th>
                    </tr>
                </thead>
                <tbody></tbody>
            </table>
            <div id="binEmpty" class="bin-empty">No meteors in this bin.</div>
        </div>
    </div>
</div>

<script>
async function toggleDashboardFullscreen() {
    const root = document.documentElement;
    const button = document.getElementById('fullscreen-btn');

    // Exit native fullscreen when it is already active.
    if (document.fullscreenElement || document.webkitFullscreenElement) {
        try {
            if (document.exitFullscreen) await document.exitFullscreen();
            else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
        } catch (error) {
            console.warn('Could not exit native fullscreen:', error);
        }
        return;
    }

    // Remove the CSS fallback if it was previously enabled.
    if (root.classList.contains('dashboard-fallback')) {
        root.classList.remove('dashboard-fallback');
        button.setAttribute('aria-label', 'Celá obrazovka');
        button.title = 'Celá obrazovka';
        return;
    }

    // Prefer the browser Fullscreen API. The embedding iframe must allow fullscreen.
    try {
        if (root.requestFullscreen) {
            await root.requestFullscreen();
            return;
        }
        if (root.webkitRequestFullscreen) {
            root.webkitRequestFullscreen();
            return;
        }
    } catch (error) {
        console.warn('Native fullscreen is unavailable; using expanded view:', error);
    }

    // Fallback for browsers that do not expose Fullscreen API in this context.
    root.classList.add('dashboard-fallback');
    button.setAttribute('aria-label', 'Zavrieť celú obrazovku');
    button.title = 'Zavrieť celú obrazovku';
}

document.addEventListener('fullscreenchange', () => {
    const button = document.getElementById('fullscreen-btn');
    if (button && !document.fullscreenElement) {
        button.setAttribute('aria-label', 'Celá obrazovka');
        button.title = 'Celá obrazovka';
    }
});
document.addEventListener('webkitfullscreenchange', () => {
    const button = document.getElementById('fullscreen-btn');
    if (button && !document.webkitFullscreenElement) {
        button.setAttribute('aria-label', 'Celá obrazovka');
        button.title = 'Celá obrazovka';
    }
});

let charts = {};
const SOLAR_LONGITUDE_BIN_COUNT = 360;

// Convert the real DOM pointer position to Chart.js logical canvas pixels.
// Do not trust MouseEvent.x/y here: on a native DOM event those are viewport
// coordinates, while Chart.js scale pixels are canvas-local coordinates.
// Mapping clientX/clientY through the rendered canvas rectangle also accounts
// for CSS sizing, browser zoom and device-pixel-ratio scaling.
function getSpectrogramEventPosition(event, chart) {
    if (!event || !chart || !chart.canvas || !chart.width || !chart.height) {
        return null;
    }

    const nativeEvent = event.native || event;
    let pointer = nativeEvent;

    if (nativeEvent.touches && nativeEvent.touches.length) {
        pointer = nativeEvent.touches[0];
    } else if (nativeEvent.changedTouches && nativeEvent.changedTouches.length) {
        pointer = nativeEvent.changedTouches[0];
    }

    const rect = chart.canvas.getBoundingClientRect();
    if (Number.isFinite(pointer.clientX) && Number.isFinite(pointer.clientY) &&
        rect.width > 0 && rect.height > 0) {
        return {
            x: (pointer.clientX - rect.left) * chart.width / rect.width,
            y: (pointer.clientY - rect.top) * chart.height / rect.height
        };
    }

    // Fallback for synthetic Chart.js events without native client coordinates.
    if (event.native && Number.isFinite(event.x) && Number.isFinite(event.y)) {
        return { x: event.x, y: event.y };
    }
    if (Chart.helpers && typeof Chart.helpers.getRelativePosition === 'function') {
        const position = Chart.helpers.getRelativePosition(event, chart);
        if (position && Number.isFinite(position.x) && Number.isFinite(position.y)) {
            return position;
        }
    }
    return null;
}

// Resolve the grid cell directly from the plot-area fractions. The matrix
// rectangles are laid out as exactly 360 equal columns and rowCount equal rows;
// using those same fractions avoids any separate scale-offset or tick rounding.
// Hover and click share this mapping, including empty bins.
function getSpectrogramCellAt(chart, canvasX, canvasY) {
    if (!chart || !chart.chartArea || !chart.data ||
        !chart.data.datasets || !chart.data.datasets[0]) {
        return null;
    }

    const area = chart.chartArea;
    if (!Number.isFinite(canvasX) || !Number.isFinite(canvasY) ||
        !Number.isFinite(area.left) || !Number.isFinite(area.right) ||
        !Number.isFinite(area.top) || !Number.isFinite(area.bottom) ||
        area.width <= 0 || area.height <= 0 ||
        canvasX < area.left || canvasX >= area.right ||
        canvasY < area.top || canvasY >= area.bottom) {
        return null;
    }

    const dataset = chart.data.datasets[0].data;
    const rowCount = dataset.length / SOLAR_LONGITUDE_BIN_COUNT;
    if (!Number.isInteger(rowCount) || rowCount <= 0) {
        return null;
    }

    const columnIndex = Math.floor(
        ((canvasX - area.left) / area.width) * SOLAR_LONGITUDE_BIN_COUNT
    );
    const rowIndex = Math.floor(
        ((canvasY - area.top) / area.height) * rowCount
    );

    if (columnIndex < 0 || columnIndex >= SOLAR_LONGITUDE_BIN_COUNT ||
        rowIndex < 0 || rowIndex >= rowCount) {
        return null;
    }

    return {
        rowIndex,
        columnIndex,
        dataIndex: rowIndex * SOLAR_LONGITUDE_BIN_COUNT + columnIndex
    };
}

// Register a dedicated interaction mode. Chart.js' default matrix hit-testing
// uses the centre of a cell to choose the nearest element; deriving the cell
// directly from the scales avoids cumulative horizontal drift.
if (Chart.Interaction && Chart.Interaction.modes) {
    Chart.Interaction.modes.spectrogramCell = function(chart, event, _options, _useFinalPosition) {
        const position = getSpectrogramEventPosition(event, chart);
        if (!position) {
            chart.$spectrogramPointer = null;
            return [];
        }

        const cell = getSpectrogramCellAt(chart, position.x, position.y);
        if (!cell) {
            chart.$spectrogramPointer = null;
            return [];
        }

        // The tooltip positioner uses the exact same native pointer coordinates.
        chart.$spectrogramPointer = position;
        const element = chart.getDatasetMeta(0).data[cell.dataIndex];
        return element ? [{ element, datasetIndex: 0, index: cell.dataIndex }] : [];
    };
}

// By default, matrix tooltips are anchored to the centre of the selected cell.
// This positioner anchors the tooltip at the actual pointer location instead.
if (Chart.Tooltip && Chart.Tooltip.positioners) {
    Chart.Tooltip.positioners.spectrogramCursor = function(_elements, eventPosition) {
        const pointer = this.chart.$spectrogramPointer || eventPosition;
        return pointer && Number.isFinite(pointer.x) && Number.isFinite(pointer.y)
            ? { x: pointer.x, y: pointer.y }
            : false;
    };
}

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
    if (!specObject || !specObject.matrix) return;

    const years = specObject.years || [];
    const canvas = document.getElementById('spectrogram');
    if (!canvas) return;

    // Always create all 1,800 matrix cells. Empty bins remain real hit targets,
    // so the mouse can identify every longitude and clicks work in empty bins too.
    const data = [];
    const counts = specObject.counts || [];
    specObject.matrix.forEach((row, rowIndex) => {
        row.forEach((value, binIndex) => {
            const recordCount = counts[rowIndex] && counts[rowIndex][binIndex] !== undefined
                ? counts[rowIndex][binIndex]
                : 0;
            data.push({
                x: binIndex + 0.5,
                y: rowIndex,
                bin: binIndex,
                row: rowIndex,
                year: years[rowIndex] !== undefined ? years[rowIndex] : '',
                v: value,
                count: recordCount
            });
        });
    });

    const annotations = {};
    const showerMeta = specObject.showers || [];
    showerMeta.forEach((shower, index) => {
        const color = SHOWER_COLORS[index % SHOWER_COLORS.length];
        annotations['shower_' + index] = {
            type: 'line',
            xMin: shower.lon,
            xMax: shower.lon,
            borderColor: color,
            borderWidth: 1,
            borderDash: [],
            label: { display: false }
        };
    });

    const rowCount = specObject.matrix.length;

    // Resolve a click from the actual chart coordinates. This is deterministic
    // for every bin (including empty bins) and does not depend on the matrix
    // plugin's nearest-element selection or the density of populated cells.
    const onCellClick = (event, _activeElements, chart) => {
        if (!event || !chart) return;
        // Hover and click use exactly the same event-to-cell mapping,
        // including empty bins and the chart's CSS/device-pixel scaling.
        const position = getSpectrogramEventPosition(event, chart);
        if (!position) return;
        const cell = getSpectrogramCellAt(chart, position.x, position.y);
        if (!cell) return;

        const yearLabel = years[cell.rowIndex] !== undefined ? years[cell.rowIndex] : '';
        openBinModal(cell.rowIndex, cell.columnIndex, yearLabel);
    };

    const chartConfig = {
        type: 'matrix',
        data: {
            datasets: [{
                data,
                width: (context) => context.chart.chartArea
                    ? context.chart.chartArea.width / SOLAR_LONGITUDE_BIN_COUNT : 1,
                height: (context) => context.chart.chartArea
                    ? context.chart.chartArea.height / rowCount : 1,
                backgroundColor(context) {
                    const value = context.raw ? context.raw.v : null;
                    // Empty bins blend into the spectrogram card background.
                    return value === null || value === undefined
                        ? '#151a1f' : getHeatmapColor(value);
                },
                borderRadius: 0,
                borderWidth: 0,
                hoverBackgroundColor: '#666'
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            // Let Chart.js perform the hit test against each matrix cell.
            // With all bins present and intersect=true, the selected element is
            // the cell actually under the pointer, not the nearest populated bin.
            events: ['mousemove', 'mouseout', 'click', 'touchstart', 'touchmove', 'touchend'],
            interaction: {
                mode: 'spectrogramCell',
                intersect: true,
                axis: 'xy'
            },
            onClick: onCellClick,
            plugins: {
                legend: { display: false },
                annotation: { annotations },
                tooltip: {
                    enabled: true,
                    mode: 'spectrogramCell',
                    position: 'spectrogramCursor',
                    intersect: true,
                    animation: { duration: 0 },
                    caretAnimationDuration: 0,
                    callbacks: {
                        title(context) {
                            const raw = context[0] ? context[0].raw : null;
                            return raw ? raw.year + '  ·  λsol ' + raw.bin + '°' : '';
                        },
                        label(context) {
                            const raw = context.raw;
                            if (!raw || raw.v === null || raw.v === undefined) {
                                return ['No records', 'Records: 0'];
                            }
                            return [
                                'Intensity: ' + raw.v.toFixed(1) + '%',
                                'Records: ' + raw.count
                            ];
                        }
                    }
                }
            },
            scales: {
                x: {
                    type: 'linear',
                    min: 0,
                    max: SOLAR_LONGITUDE_BIN_COUNT,
                    offset: false,
                    ticks: {
                        color: '#888',
                        stepSize: 30,
                        callback: (value) => value === 360 ? '360°' : value + '°'
                    },
                    grid: { color: '#222' }
                },
                y: {
                    type: 'linear',
                    min: -0.5,
                    max: rowCount - 0.5,
                    reverse: true,
                    offset: false,
                    afterBuildTicks(scale) {
                        // Force one tick at each row centre. These labels therefore
                        // line up with the five rendered solar-year strips.
                        scale.ticks = years.map((year, index) => ({ value: index }));
                    },
                    ticks: {
                        color: '#888',
                        autoSkip: false,
                        maxRotation: 0,
                        callback: (value) => {
                            const index = Math.round(Number(value));
                            return Math.abs(Number(value) - index) < 1e-8 && years[index] !== undefined
                                ? years[index] : '';
                        }
                    },
                    grid: { display: false }
                }
            }
        }
    };

    if (charts.spec) {
        charts.spec.data.datasets[0].data = data;
        charts.spec.options.scales = chartConfig.options.scales;
        charts.spec.options.interaction = chartConfig.options.interaction;
        charts.spec.options.events = chartConfig.options.events;
        charts.spec.options.onClick = onCellClick;
        charts.spec.options.plugins.annotation.annotations = annotations;
        charts.spec.options.plugins.tooltip = chartConfig.options.plugins.tooltip;
        charts.spec.update('none');
    } else {
        charts.spec = new Chart(canvas, chartConfig);
    }

    const legendEl = document.getElementById('showers');
    if (legendEl) {
        legendEl.innerHTML = '';
        showerMeta.forEach((shower, index) => {
            const color = SHOWER_COLORS[index % SHOWER_COLORS.length];
            const row = document.createElement('div');
            row.className = 'legend-row';
            const swatch = document.createElement('span');
            swatch.className = 'legend-swatch';
            swatch.style.background = color;
            const text = document.createElement('span');
            text.innerText = shower.name + ' (' + shower.lon + '°)';
            row.appendChild(swatch);
            row.appendChild(text);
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

    fetch('/api/bin?r=' + rowIdx + '&c=' + colIdx, { cache: 'no-store' })
        .then(response => {
            if (!response.ok) {
                throw new Error('HTTP ' + response.status);
            }
            return response.json();
        })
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
                    m.radial_wind_ms !== undefined && m.radial_wind_ms !== null
                        ? Number(m.radial_wind_ms).toFixed(2)
                        : '-',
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

let dashboardUpdateInProgress = false;
async function update(){
    if (dashboardUpdateInProgress) return;
    dashboardUpdateInProgress = true;
    try {
        const response = await fetch('/api/data', { cache: 'no-store' });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        const d = await response.json();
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
            if(!top || !top.id) {
                ['id', 'dur', 'snr', 'peaks', 'date_info'].forEach(suffix => {
                    const element = document.getElementById(prefix + '_' + suffix);
                    if(element) element.innerText = '-';
                });
                ['size', 'weight', 'q', 'LOS_speed', 'radial_wind_ms'].forEach(suffix => {
                    const element = document.getElementById(prefix + '_' + suffix);
                    if(element) element.innerText = '~ -';
                });
                return;
            }
            document.getElementById(prefix + '_id').innerText = top.id;
            document.getElementById(prefix + '_dur').innerText = top.duration;
            document.getElementById(prefix + '_snr').innerText = top.snr ?? "-";
            document.getElementById(prefix + '_size').innerText = "~ " + top.size;
            document.getElementById(prefix + '_weight').innerText = "~ " + top.weight;
            document.getElementById(prefix + '_q').innerText = "~ " + top.q;
            document.getElementById(prefix + '_radial_wind_ms').innerText =
                top.radial_wind_ms !== null && top.radial_wind_ms !== undefined
                    ? "~ " + Number(top.radial_wind_ms).toFixed(2)
                    : "~ -";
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
        else { charts.c24.data.labels=d.charts.h24.labels; charts.c24.data.datasets[0].data=d.charts.h24.data; charts.c24.update('none'); }

        if(!charts.cm) charts.cm=makeChart('cm', d.charts.month.labels, d.charts.month.data, '#ff8800', 'Month (Daily)');
        else { charts.cm.data.labels=d.charts.month.labels; charts.cm.data.datasets[0].data=d.charts.month.data; charts.cm.update('none'); }
    } catch (error) {
        console.warn('Dashboard data refresh failed:', error);
    } finally {
        dashboardUpdateInProgress = false;
    }
}

// Spectrogram refreshes only every 15 minutes (matching the backend cron),
// so it always reflects the latest newly loaded records.
let spectrogramUpdateInProgress = false;
async function updateSpectrogram(){
    if (spectrogramUpdateInProgress) return;
    spectrogramUpdateInProgress = true;
    try {
        const response = await fetch('/api/data', { cache: 'no-store' });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        const d = await response.json();
        if(d && d.spectrogram_data && d.spectrogram_data.matrix) {
            renderSpectrogram(d.spectrogram_data);
        }
    } catch (error) {
        console.warn('Spectrogram refresh failed:', error);
    } finally {
        spectrogramUpdateInProgress = false;
    }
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
        connection = connect_database()
        try:
            cursor = connection.cursor()
            migrate_database(cursor)
            rebuild_top_meteor_records(cursor)
            _set_metadata(cursor, "top_record_model_version", TOP_RECORD_MODEL_VERSION)
            connection.commit()
            logger.info("[TOP] Top-meteor histories rebuilt.")
        finally:
            connection.close()
    else:
        update_dashboard_state()
        start_scheduler()
        try:
            app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False, threaded=True)
        finally:
            if scheduler and scheduler.running:
                scheduler.shutdown(wait=False)
