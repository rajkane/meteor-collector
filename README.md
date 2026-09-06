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
- **Persistent all-time meteor records** with measured duration and SNR plus estimated size, mass, and electron line density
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

---

## 🔗 Web API

The dashboard provides a JSON API endpoint:

```
GET /api/data
```

Returns all dashboard data (statistics, charts, top meteor, FFT data, spectrogram) in JSON format.

The top-meteor panel displays a persistent all-time record. Its `SNR` is the measured
maximum event SNR in dB; size, weight, and electron line density are derived estimates.
Records with available SNR use the event score:

```
event_score = duration_seconds * 10 ** (max_snr / 10)
```

Historical records without SNR retain duration as their fallback score. Every event
that exceeds the current score is saved to the record history.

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

Table `top_meteor_records` is created and maintained by `dashboard.py`:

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
