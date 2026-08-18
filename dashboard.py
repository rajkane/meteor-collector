import sqlite3
import time
import os
import datetime
import calendar
import shutil
import math
import logging
from logging import StreamHandler
from collections import defaultdict
from flask import Flask, render_template_string, jsonify
import numpy as np
from scipy.signal import lombscargle
from apscheduler.schedulers.background import BackgroundScheduler

app = Flask(__name__)

# Cesty k databáze v rámci projektu meteor-collector
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "hlohovec.sqlite3")
DB_TEMP = os.path.join(BASE_DIR, "hlohovec_web.tmp")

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

# Globálny stav pre Web API
state = {
    "stats": {"last_hour": 0, "today": 0, "month": 0, "last_time": "-", "last_dur": "-"},
    "top_meteor": {"id": "-", "duration": "-", "size": "-", "weight": "-", "q": "-", "date": "-", "time": "-"},
    "charts": {
        "h24": {"labels": [f"{h:02d}" for h in range(24)], "data": [0] * 24},
        "month": {"labels": [f"{d:02d}" for d in range(1, 31)], "data": [0] * 30},
        "year": {"labels": [f"{m:02d}" for m in range(1, 13)], "data": [0] * 12}
    },
    "table": {"columns": [], "rows": []},
    "fft_data": {"labels": [], "values": [], "sigmas": {"3sigma": 0, "5sigma": 0}},
    "spectrogram_data": {"matrix": [[0.0] * 31 for _ in range(12)], "year_label": "-"}
}

# Globálne vyhradená pamäť pre dočítavanie noviniek bez reloaded celej DB
memory_rows = []
last_processed_id = 0

# Filtračné limity
BLOCKED_TOP_IDS = {534}
MAX_CAPTURE_MS = 50_000
NON_METEOR_LONG_MS = 20_000
NON_METEOR_DRIFT_HZ = 800
NON_METEOR_MIN_PEAKS_LONG = 3
NON_METEOR_LOW_PEAK_RATIO = 0.20


def _row_value(row, key, default=0):
    try:
        value = row[key]
    except Exception:
        value = row.get(key, default) if isinstance(row, dict) else default
    return default if value is None else value


def is_probable_meteor_row(row):
    """Filtrácia artefaktov a ne-meteoritických ozvien."""
    lasting_ms = int(_row_value(row, "lasting_ms", 0))
    peaks_count = int(_row_value(row, "peaks_count", 0))
    lasting_scans = int(_row_value(row, "lasting_scans", 0))
    freq_shift = abs(int(_row_value(row, "freq_shift", 0)))
    peak_ratio = (peaks_count / lasting_scans) if lasting_scans > 0 else 0.0

    if lasting_ms >= MAX_CAPTURE_MS:
        return False
    if lasting_ms >= NON_METEOR_LONG_MS:
        return False
    if lasting_ms >= 10_000 and peaks_count <= NON_METEOR_MIN_PEAKS_LONG:
        return False
    if lasting_ms >= 10_000 and freq_shift >= NON_METEOR_DRIFT_HZ:
        return False
    if lasting_ms >= 15_000 and peak_ratio < NON_METEOR_LOW_PEAK_RATIO:
        return False

    return True


def calculate_fft_and_spectrogram(rows_fall):
    if not rows_fall:
        return

    # 1. Lomb-Scargle Analýza (vrátená do pôvodného stavu bez filtrovania bodov)
    try:
        dates_extracted = []
        for row in rows_fall:
            try:
                dates_extracted.append(datetime.datetime.strptime(row["utc_date"], "%Y-%m-%d"))
            except Exception:
                pass

        if dates_extracted:
            min_date = min(dates_extracted)
            max_date = max(dates_extracted)
            celkovo_dni = (max_date - min_date).days + 1
            if celkovo_dni < 45:
                celkovo_dni = 45

            daily_timeline = [0.0] * celkovo_dni
            for row in rows_fall:
                try:
                    dt = datetime.datetime.strptime(row["utc_date"], "%Y-%m-%d")
                    day_idx = (dt - min_date).days
                    if 0 <= day_idx < celkovo_dni:
                        daily_timeline[day_idx] += float(row["lasting_ms"]) / 1000.0
                except Exception:
                    pass

            t_days = np.arange(0, celkovo_dni, dtype=float)
            y_vals = np.array(daily_timeline, dtype=float)

            y_mean = np.mean(y_vals)
            y_std = np.std(y_vals)
            y_detrended = (y_vals - y_mean) / (y_std if y_std > 0 else 1.0)

            ls_periods = np.logspace(np.log10(7200 / 86400), np.log10(365.0), 8192)
            ls_frequencies = 2 * np.pi / ls_periods

            ls_power = lombscargle(t_days, y_detrended, ls_frequencies)

            power_mean = np.mean(ls_power)
            power_std = np.std(ls_power)

            sigma_3_level = power_mean + 3 * power_std
            sigma_5_level = power_mean + 5 * power_std

            # Odosielame všetky dáta pre zachovanie plynulosti a celistvosti krivky grafu
            state["fft_data"] = {
                "labels": [float(p) for p in ls_periods],
                "values": [float(v) for v in ls_power],
                "sigmas": {
                    "3sigma": float(sigma_3_level),
                    "5sigma": float(sigma_5_level)
                }
            }
    except Exception as e:
        logger.exception("FFT error: %s", e)

    # 2. Ročný Spektrogram (Waterfall Matrix)
    try:
        spec_matrix = [[0.0] * 31 for _ in range(12)]
        dates_extracted = []
        for row in rows_fall:
            try:
                dates_extracted.append(datetime.datetime.strptime(row["utc_date"], "%Y-%m-%d"))
            except Exception:
                pass

        target_year = datetime.datetime.now().year
        if dates_extracted:
            target_year = max(dates_extracted).year

        for row in rows_fall:
            try:
                if row["utc_date"].startswith(str(target_year)):
                    dt = datetime.datetime.strptime(row["utc_date"], "%Y-%m-%d")
                    m_idx = dt.month - 1
                    d_idx = dt.day - 1
                    spec_matrix[m_idx][d_idx] += float(row["lasting_ms"]) / 1000.0
            except Exception:
                pass

        max_val = 0.0
        for m in range(12):
            for d in range(31):
                spec_matrix[m][d] = math.log1p(spec_matrix[m][d])
                if spec_matrix[m][d] > max_val:
                    max_val = spec_matrix[m][d]

        if max_val > 0:
            for m in range(12):
                for d in range(31):
                    spec_matrix[m][d] = (spec_matrix[m][d] / max_val) * 100.0

        state["spectrogram_data"] = {
            "matrix": spec_matrix,
            "year_label": str(target_year)
        }
    except Exception as e:
        logger.exception("Spectrogram error: %s", e)


def update_dashboard_state():
    """Táto funkcia sa spustí presne o 00, 15, 30, 45 minúte a načítava iba nové záznamy."""
    global memory_rows, last_processed_id

    logger.info("[CRON] Kontrolujem a načítavam najnovšie záznamy z databázy...")

    if not os.path.exists(DB_PATH):
        logger.warning("Databáza %s neexistuje!", DB_PATH)
        return

    try:
        shutil.copy2(DB_PATH, DB_TEMP)
        conn = sqlite3.connect(DB_TEMP)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()

        cur.execute(
            "SELECT * FROM automatic_data WHERE id > ? AND event_status='Fall' AND lasting_ms < ? ORDER BY id ASC",
            (last_processed_id, MAX_CAPTURE_MS)
        )
        new_rows = cur.fetchall()
        column_names = [d[0] for d in cur.description] if cur.description else []

        if new_rows:
            filtered_new = [r for r in new_rows if int(r["id"]) not in BLOCKED_TOP_IDS and is_probable_meteor_row(r)]
            memory_rows.extend(filtered_new)
            last_processed_id = max(int(r["id"]) for r in new_rows)
            logger.info(f"[CRON] Pridaných {len(filtered_new)} nových záznamov. Celkovo v pamäti: {len(memory_rows)}")
        else:
            logger.info("[CRON] Žiadne nové záznamy v databáze.")

        conn.close()

        if not memory_rows:
            return

        rows_fall = sorted(memory_rows, key=lambda r: int(r["id"]), reverse=True)

        calculate_fft_and_spectrogram(rows_fall)

        now = datetime.datetime.now(datetime.timezone.utc)
        today = now.strftime("%Y-%m-%d")
        month = now.strftime("%Y-%m")

        top_row = max(rows_fall, key=lambda r: r["lasting_ms"]) if rows_fall else None
        top_data = {}
        if top_row:
            dur_s = top_row["lasting_ms"] / 1000.0
            q_val = (dur_s / (7e-14)) if dur_s > 0 else 0
            weight_mg = dur_s * 15
            size_mm = (dur_s ** (1 / 3)) * 2.5 if dur_s > 0 else 0

            top_data = {
                "id": top_row["id"], "duration": top_row["lasting_ms"],
                "size": round(size_mm, 2), "weight": round(weight_mg, 2),
                "q": f"{q_val:.2e}", "date": top_row["utc_date"], "time": top_row["utc_time"]
            }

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

        ydata_map = defaultdict(int)
        year_prefix = str(now.year)
        for row in rows_fall:
            if row["utc_date"].startswith(year_prefix):
                ydata_map[row["utc_date"][5:7]] += 1
        months_labels = [f"{m:02d}" for m in range(1, 13)]
        months_data = [ydata_map.get(m, 0) for m in months_labels]

        state["stats"] = {
            "last_hour": hour_count, "today": today_count, "month": month_count,
            "last_time": last_time, "last_dur": last_dur
        }
        state["top_meteor"] = top_data
        state["charts"]["h24"] = {"labels": hours, "data": hours_data}
        state["charts"]["month"] = {"labels": days_labels, "data": days_data}
        state["charts"]["year"] = {"labels": months_labels, "data": months_data}
        state["table"] = {"columns": column_names, "rows": [list(r) for r in rows_fall[:50]]}

        logger.info("[CRON] Aktualizácia stavu úspešná.")
    except Exception as e:
        logger.exception("Aktualizácia stavu zlyhala: %s", e)


scheduler = BackgroundScheduler()
scheduler.add_job(update_dashboard_state, 'cron', minute='0,15,30,45')
scheduler.start()


@app.route("/api/data")
def api():
    return jsonify(state)


@app.route("/")
def index():
    return render_template_string("""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Meteor Radar Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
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

.top-card { background: linear-gradient(145deg, #1a2026, #151a1f); border: 2px solid #00ff88; padding: 25px; border-radius: 15px; margin-bottom: 20px; position: relative; }
.top-card h2 { color: #00ff88; margin-top: 0; text-transform: uppercase; letter-spacing: 2px; text-align: center; }
.top-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 20px; text-align: center; }
.top-item label { display: block; color: #888; font-size: 14px; margin-bottom: 5px; }
.top-item span { font-size: 24px; font-weight: bold; color: #fff; }
.top-item .unit { font-size: 14px; color: #00ff88; margin-left: 4px; }

canvas { width:100% !important; height:250px !important; }

.spectrogram-container { width:100%; height:250px; display:flex; flex-direction:column; justify-content:space-between; box-sizing:border-box; background:#111; padding:5px; border-radius:5px;}
.spec-row { display:flex; flex:1; width:100%; align-items:center; margin:1px 0; }
.spec-label { width:40px; font-size:11px; color:#aaa; text-align:right; padding-right:8px; font-weight:bold; }
.spec-bins { display:flex; flex:1; height:100%; gap:1px; }
.spec-bin { flex:1; height:100%; background:#1a1a1a; border-radius:1px; }
.spec-hours { display:flex; width:100%; padding-left:40px; justify-content:space-between; font-size:11px; color:#888; margin-top:6px; box-sizing:border-box;}

.hidden-table-box { display: none !important; }

@media(max-width:768px){ .card .big{font-size:50px;} #last_val{font-size:20px;} }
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

<div class="top-card">
    <h2>TOP Meteor (All-Time Record)</h2>
    <div class="top-grid">
        <div class="top-item"><label>ID</label><span id="top_id">-</span></div>
        <div class="top-item"><label>Duration</label><span id="top_dur">-</span><span class="unit">ms</span></div>
        <div class="top-item"><label>Size</label><span id="top_size">~ -</span><span class="unit">mm</span></div>
        <div class="top-item"><label>Weight</label><span id="top_weight">~ -</span><span class="unit">mg</span></div>
        <div class="top-item"><label>q (Density)</label><span id="top_q">-</span><span class="unit">el/m</span></div>
    </div>
    <div style="text-align:center; margin-top:15px; font-size:12px; color:#555;" id="top_date_info"></div>
</div>

<div class="grid">
<div class="card"><canvas id="c24"></canvas></div>
<div class="card"><canvas id="cm"></canvas></div>
<div class="card"><canvas id="cy"></canvas></div>
</div>

<div class="grid-2">
    <div class="card">
        <h3 style="color:#00ff88; margin:0 0 10px 0; font-size:14px; text-transform:uppercase; letter-spacing:1px;">Long-term Activity Periodicity (Lomb-Scargle Analysis)</h3>
        <canvas id="cfft"></canvas>
    </div>
    <div class="card">
        <h3 style="color:#ff007f; margin:0 0 10px 0; font-size:14px; text-transform:uppercase; letter-spacing:1px;">Yearly Meteor Shower Spectrogram (Waterfall) <span id="spec_year"></span></h3>
        <div class="spectrogram-container" id="spectrogram"></div>
        <div class="spec-hours">
            <span>01 day</span><span>05</span><span>10</span><span>15</span><span>20</span><span>25</span><span>31 day</span>
        </div>
    </div>
</div>

<div class="hidden-table-box">
    <table id="tbl"></table>
</div>

<script>
let charts = {};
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
            plugins:{legend:{labels:{color:'#e0e0e0'}}},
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
    if(!val || val === 0) return '#16161a';
    let r = Math.floor(Math.min(255, (val / 100) * 510));
    let g = Math.floor(Math.min(255, 510 - (val / 100) * 510));
    if (val > 50) { g = Math.floor(Math.min(255, (100 - val) * 5.1)); }
    let b = Math.floor(Math.max(30, 255 - (val / 100) * 510));
    return `rgb(${r},${g},${b})`;
}

function renderSpectrogram(specObject) {
    const container = document.getElementById('spectrogram');
    if(!container || !specObject || !specObject.matrix) return;
    container.innerHTML = '';

    specObject.matrix.forEach((row, mIdx) => {
        const rowDiv = document.createElement('div');
        rowDiv.className = 'spec-row';

        const label = document.createElement('div');
        label.className = 'spec-label';
        label.innerText = monthsLabels[mIdx];
        rowDiv.appendChild(label);

        const binsDiv = document.createElement('div');
        binsDiv.className = 'spec-bins';

        row.forEach((val, dIdx) => {
            const bin = document.createElement('div');
            bin.className = 'spec-bin';
            bin.style.backgroundColor = getHeatmapColor(val);
            bin.title = `${monthsLabels[mIdx]} ${dIdx + 1}, Intensity: ${val.toFixed(1)}%`;
            binsDiv.appendChild(bin);
        });

        rowDiv.appendChild(binsDiv);
        container.appendChild(rowDiv);
    });
}

function update(){
    fetch('/api/data').then(r=>r.json()).then(d=>{
        if(!d) return;

        document.getElementById('last_hour_val').innerText = d.stats.last_hour;
        document.getElementById('today_val').innerText = d.stats.today;
        document.getElementById('month_val').innerText = d.stats.month;
        document.getElementById('last_val').innerText = d.stats.last_time + " (" + d.stats.last_dur + "s)";

        const top = d.top_meteor;
        if(top.id){
            document.getElementById('top_id').innerText = top.id;
            document.getElementById('top_dur').innerText = top.duration;
            document.getElementById('top_size').innerText = "~ " + top.size;
            document.getElementById('top_weight').innerText = "~ " + top.weight;
            document.getElementById('top_q').innerText = "~ " + top.q;
            document.getElementById('top_date_info').innerText = top.date ? ("Detected on " + top.date + " at " + top.time + " UTC") : "";
        }

        if(!charts.c24) charts.c24=makeChart('c24', d.charts.h24.labels, d.charts.h24.data, '#00ff88', 'Today (Hourly)');
        else { charts.c24.data.labels=d.charts.h24.labels; charts.c24.data.datasets[0].data=d.charts.h24.data; charts.c24.update(); }

        if(!charts.cm) charts.cm=makeChart('cm', d.charts.month.labels, d.charts.month.data, '#ff8800', 'Month (Daily)');
        else { charts.cm.data.labels=d.charts.month.labels; charts.cm.data.datasets[0].data=d.charts.month.data; charts.cm.update(); }

        if(!charts.cy) charts.cy=makeChart('cy', d.charts.year.labels, d.charts.year.data, '#0088ff', 'Year (Monthly)');
        else { charts.cy.data.labels=d.charts.year.labels; charts.cy.data.datasets[0].data=d.charts.year.data; charts.cy.update(); }

        if(d.fft_data && d.fft_data.labels && d.fft_data.labels.length > 0) {
            const labels = d.fft_data.labels;
            const values = d.fft_data.values;
            const sigmas = d.fft_data.sigmas;

            const data3sigma = labels.map(() => sigmas['3sigma']);
            const data5sigma = labels.map(() => sigmas['5sigma']);

            if(!charts.cfft) {
                charts.cfft = new Chart(document.getElementById('cfft'), {
                    type: 'line',
                    data: {
                        labels: labels,
                        datasets: [
                            { label: 'Spectral Power', data: values, borderColor: '#ab47bc', fill: false, pointRadius: 0, borderWidth: 1 },
                            { label: '3σ Level', data: data3sigma, borderColor: '#ffca28', borderDash: [5,5], pointRadius: 0, borderWidth: 1 },
                            { label: '5σ Level', data: data5sigma, borderColor: '#ef5350', borderDash: [5,5], pointRadius: 0, borderWidth: 1 }
                        ]
                    },
                    options: {
                        responsive: true,
                        maintainAspectRatio: false,
                        plugins: { legend: { labels: { color: '#e0e0e0' } } },
                        scales: {
                            y: { beginAtZero: true, ticks: { color: '#888' }, grid: { color: '#222' } },
                            x: { 
                                type: 'logarithmic',
                                ticks: { 
                                    color: '#00ff88',
                                    callback: function(v) {
                                        let num = Number(v);
                                        if (num < 1.0) return (num * 24).toFixed(1) + 'h';
                                        if (num >= 28.0 && num < 365.0) return (num / 30.44).toFixed(1) + 'm';
                                        if (num >= 365.0) return (num / 365.0).toFixed(1) + 'y';
                                        return num.toFixed(1) + 'd';
                                    }
                                },
                                grid: { color: '#222' }
                            }
                        }
                    }
                });
            } else { 
                charts.cfft.data.labels = labels;
                charts.cfft.data.datasets[0].data = values;
                charts.cfft.data.datasets[1].data = data3sigma;
                charts.cfft.data.datasets[2].data = data5sigma;
                charts.cfft.update(); 
            }
        }
        else if(charts.cfft) {
            charts.cfft.data.labels = [];
            charts.cfft.data.datasets[0].data = [];
            charts.cfft.data.datasets[1].data = [];
            charts.cfft.data.datasets[2].data = [];
            charts.cfft.update();
        }

        if(d.spectrogram_data && d.spectrogram_data.matrix) {
            document.getElementById('spec_year').innerText = d.spectrogram_data.year_label ? ("(" + d.spectrogram_data.year_label + ")") : "";
            renderSpectrogram(d.spectrogram_data);
        }
    });
}

setInterval(update, 30000);
update();
</script>
</body>
</html>
""")


if __name__ == "__main__":
    update_dashboard_state()
    app.run(host="0.0.0.0", port=5000)