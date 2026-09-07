# Meteor Radar Collector – GRAVES Hlohovec

A passive meteor detection system using **GRAVES radar** signals (143.050 MHz) reflected off meteor trails, with a receiving station in Hlohovec.

The system consists of two main components:

1. **Data Collector** (`collector.py`) – continuous processing of the RF spectrum from an RTL-SDR tuner with DSP-based meteor echo detection, storing events into a SQLite database.
2. **Web Dashboard** (`dashboard.py`) – a Flask web application visualizing the collected data (statistics, charts, Lomb-Scargle analysis, yearly spectrogram).

---

## 🚀 Features

- **Real-time meteor echo detection** via DSP analysis (SNR, Doppler shift, spectral peak count)
- **Event persistence** into a SQLite database (duration, SNR, Doppler shift, scan/peak counts)
- **Web dashboard** with an overview of statistics over the last hour / day / month / year
- **Persistent all-time records** for the longest and strongest meteor echoes
- **Lomb-Scargle periodicity analysis** to reveal long-term meteor activity cycles
- **Yearly spectrogram** (waterfall heatmap) of meteor activity intensity by day
- **Automated data refresh** in the dashboard at 15-minute intervals (APScheduler)
- **Artifact and non-meteor echo filtering** (removes noise, long spurious signals)

---

## 📦 Requirements

- **Python 3.8+**
- **RTL-SDR** compatible receiver (RTL-SDR Blog V4)
- **`rtl_power`** utility from the `rtl-sdr` package (system dependency, invoked by `collector.py`)

### Python dependencies

Install the dependencies from `requirements.txt`:

```bash
pip install -r requirements.txt
```

### System installation of the RTL receiver (Linux)

```bash
sudo apt install rtl-sdr
```

---

## ⚙️ Configuration

The main parameters are defined at the top of `collector.py`:

| Constant | Value | Description |
|----------|-------|-------------|
| `DB_PATH` | `./hlohovec.sqlite3` | Path to the SQLite database |
| `TUNER_GAIN` | `40.2` | Hardware tuner gain [dB] |
| `THRESHOLD_DB` | `12.0` | Detection threshold above the dynamic noise floor [dB] |
| `TARGET_FREQ_HZ` | `143050000` | GRAVES radar frequency [Hz] |
| `SWEEP_RANGE` | `143.025M:143.075M:20` | Frequency span and FFT step [Hz] |
| `MIN_DURATION_MS` | `100` | Minimum echo duration required for storage |

The collector always resolves its SQLite database relative to `collector.py`, so it
uses the same `hlohovec.sqlite3` file regardless of the service working directory.

---

## 🖥️ Running

### Running the data collector

```bash
python collector.py
```

The collector runs continuously and displays a real-time SNR meter with detections. Events are stored into the database.

### Running the web dashboard

```bash
python dashboard.py
```

The dashboard will be available at `http://localhost:5000` (or `http://SERVER_IP:5000` from other devices on the network).

To rebuild both derived record histories after changing a ranking rule or an
estimation formula, run:

```bash
python dashboard.py --rebuild-top-records
```

The collector enables SQLite WAL mode and both applications use a busy timeout, so
the dashboard can read while new detections are being written.

Solar longitude is calculated from the installed Astropy time conversion. If that
conversion fails, the dashboard logs a warning and uses a tested approximation that
matches the primary model to within `0.1°` for representative dates.

---

## 🔗 Web API

The dashboard provides a JSON API endpoint:

```
GET /api/data
```

Returns all dashboard data (statistics, charts, top meteor, FFT data, spectrogram) in JSON format.

The dashboard displays two persistent all-time records. `Longest Echo` ranks filtered
detections by `lasting_ms`. `Strongest Echo` ranks only detections with measured SNR
by the event score:

```
event_score = duration_seconds * 10 ** (max_snr / 10)
```

Each category stores only the sequence of events that set a new record. `SNR` is the
measured maximum event SNR in dB; size, weight, and electron line density are derived
estimates. The derived line density uses the overdense-trail relation with GRAVES
frequency `143.050 MHz` and diffusion coefficient $D = 2.0\ \mathrm{m^2/s}$.

---

## 📊 Database schema

Table `automatic_data`:

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER | Primary key (auto-increment) |
| `utc_date` | TEXT | Detection date [UTC] |
| `utc_time` | TEXT | Detection time [UTC] |
| `event_status` | TEXT | Event status (`Fall`) |
| `lasting_ms` | INTEGER | Echo duration [ms] |
| `peaks_count` | INTEGER | Total number of spectral peaks |
| `lasting_scans` | INTEGER | Number of FFT scans during the event |
| `freq_shift` | INTEGER | Dominant Doppler shift [Hz] |
| `max_snr` | REAL | Maximum SNR during the event [dB] |

Table `top_meteor_records` stores the record history for `Longest Echo`. Table
`strongest_echo_records` has the identical schema and stores the `Strongest Echo`
history. Both are created and maintained by `dashboard.py`:

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER | Primary key (auto-increment) |
| `source_event_id` | INTEGER | Unique source ID from `automatic_data` |
| `utc_date` | TEXT | Detection date [UTC] |
| `utc_time` | TEXT | Detection time [UTC] |
| `lasting_ms` | INTEGER | Echo duration [ms] |
| `max_snr` | REAL | Measured maximum SNR [dB], if available |
| `event_score` | REAL | Score used to identify all-time records |
| `size_mm` | REAL | Estimated meteoroid diameter [mm] |
| `weight_mg` | REAL | Estimated meteoroid mass [mg] |
| `q_el_per_m` | REAL | Estimated electron line density [el/m] |
| `recorded_at` | TEXT | UTC time when the record was stored |

Table `blocked_events` stores event IDs intentionally excluded from dashboard products,
with an audit reason and timestamp.

---

## Testing and Migration

Run the automated core tests with:

```bash
python -m unittest -v test_dashboard
```

Create a cleaned, Fall-only database with explicit input and output paths:

```bash
python migration_old_data.py input.sqlite3 hlohovec_clean.sqlite3
```

Use `--overwrite` only when replacing an existing destination database intentionally.

On the Raspberry Pi, the collector and dashboard run through
`meteor-collector.service` and `meteor-dashboard.service`. After deploying source-code
changes, restart the affected service with `sudo systemctl restart meteor-collector` or
`sudo systemctl restart meteor-dashboard`.

---

## 🗂️ Project structure

```
meteor-collector/
├── collector.py           # DSP detector + data acquisition
├── dashboard.py           # Flask web dashboard
├── migration_old_data.py  # Legacy data migration to a cleaned DB
├── test.py                # Test script (SNR meter display)
├── requirements.txt       # Python dependencies
├── .gitignore             # Ignored files
└── README.md              # This documentation
```

---

## ⚠️ Notes

- The project is designed as a **passive** meteor radar (it does not transmit any signal).
- `collector.py` is optimized for running as a `systemd` service (without intrusive terminal output).
- The database, logs, and virtual environment are in `.gitignore` and will **not** be versioned on GitHub.

---

## 📄 License

This project is private. Distribution and commercial use without the author's permission is prohibited.
