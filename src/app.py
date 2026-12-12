
from flask import Flask, jsonify, render_template
import sqlite3
import subprocess
import os
import re
from datetime import datetime
from pathlib import Path

app = Flask(__name__)

DB_PATH = os.environ.get("ARM_DB_PATH", "/home/arm/db/arm.db")
ARM_LOG_DIR = Path(os.environ.get("ARM_LOG_DIR", "/home/arm/logs"))
ARM_SERVICE_NAME = os.environ.get("ARM_SERVICE_NAME", "armui")


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/api/service")
def service():
    result = subprocess.run(
        ["systemctl", "is-active", ARM_SERVICE_NAME],
        capture_output=True,
        text=True
    )

    return jsonify({
        "service": ARM_SERVICE_NAME,
        "status": result.stdout.strip()
    })


@app.route("/api/jobs")
def jobs():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row

    rows = connection.execute("""
        SELECT job_id, title, status, start_time,
       stop_time, no_of_titles, errors, logfile, path
        FROM job
        ORDER BY job_id DESC
        LIMIT 10
    """).fetchall()

    connection.close()

    return jsonify([dict(row) for row in rows])


@app.route("/api/activity")
def activity():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row

    job = connection.execute("""
        SELECT j.job_id, j.title, j.status, j.start_time, j.stop_time,
               j.no_of_titles, j.logfile, j.path, j.errors, j.disctype,
               c.HB_PRESET_DVD, c.HB_ARGS_DVD, c.HB_PRESET_BD, c.HB_ARGS_BD
        FROM job AS j
        LEFT JOIN config AS c ON c.job_id = j.job_id
        ORDER BY j.job_id DESC
        LIMIT 1
    """).fetchone()

    connection.close()

    if job is None:
        return jsonify({"activity": "Idle", "message": "No jobs recorded"})

    data = dict(job)
    status = data["status"]
    active = data["stop_time"] is None and status not in ("success", "fail")

    if status == "fail":
        activity_status = "Failed"
    elif status == "success":
        activity_status = "Completed"
    elif status == "transcoding":
        activity_status = "Transcoding"
    elif status == "ripping":
        activity_status = "Ripping"
    elif status == "info":
        activity_status = "Scanning disc"
    elif status == "waiting_transcode":
        activity_status = "Waiting for transcoding"
    elif status == "waiting":
        activity_status = "Waiting"
    elif active:
        activity_status = "Processing"
    else:
        activity_status = "Idle"

    result = {
        "job_id": data["job_id"],
        "title": data["title"],
        "activity": activity_status,
        "active": active,
        "status": status,
        "stage": None,
	"current_file": None,
        "current_file_number": None,
        "total_files": None,
        "progress": None,
        "fps": None,
        "eta": None,
        "disc_eta_seconds": None,
        "disc_eta_ripping_seconds": None,
        "disc_eta_encoding_seconds": None,
        "disc_eta_ripping_progress": 0,
        "disc_eta_encoding_progress": 0,
        "disc_eta_text": "Calibrating",
        "disc_eta_detail": "Collecting ripping and encoding timings",
        "current_title": None,
        "total_titles": data["no_of_titles"],
        "errors": data["errors"],
        "latest_log": None,
        "encoding": {
            "encoder_configured": None,
            "encoder_reported": None,
            "handbrake_preset": None,
            "quality": None,
            "encoder_preset": None,
            "audio_options": None,
            "arguments": None
        }
    }

    # Use the per-job configuration snapshot, not the current global YAML.
    if data.get("disctype") == "dvd":
        hb_args = data.get("HB_ARGS_DVD") or ""
        hb_preset = data.get("HB_PRESET_DVD")
    elif data.get("disctype") == "bluray":
        hb_args = data.get("HB_ARGS_BD") or ""
        hb_preset = data.get("HB_PRESET_BD")
    else:
        hb_args = ""
        hb_preset = None

    configured_encoder = re.search(r"--encoder\s+(\S+)", hb_args)
    quality = re.search(r"--quality\s+(\S+)", hb_args)
    encoder_preset = re.search(r"--encoder-preset\s+(\S+)", hb_args)
    audio_options = " ".join(
        part for part in hb_args.split()
        if part.startswith("--audio") or part.startswith("--aencoder")
    )
    result["encoding"].update({
        "encoder_configured": configured_encoder.group(1) if configured_encoder else None,
        "handbrake_preset": hb_preset,
        "quality": quality.group(1) if quality else None,
        "encoder_preset": encoder_preset.group(1) if encoder_preset else None,
        "audio_options": audio_options or None,
        "arguments": hb_args or None
    })

    # Read the MakeMKV progress file
    progress_file = ARM_LOG_DIR / "progress" / f"{data['job_id']}.log"

    if progress_file.is_file():
        lines = progress_file.read_text(errors="replace").splitlines()

        for line in reversed(lines):
            if line.startswith("PRGV:") and result["progress"] is None:
                match = re.search(r"PRGV:(\d+),(\d+),(\d+)", line)
                if match:
                    current, _, maximum = map(int, match.groups())
                    if maximum:
                        result["progress"] = round(current / maximum * 100, 1)

            elif line.startswith("PRGC:") and result["stage"] is None:
                match = re.search(r'PRGC:\d+,\d+,"([^"]+)"', line)
                if match:
                    result["stage"] = match.group(1)

            elif result["progress"] is not None and result["stage"] is not None:
                break

    # Read the job log, including HandBrake progress
    logfile = data.get("logfile")
    job_lines = []

    if logfile and Path(logfile).name == logfile:
        log_path = ARM_LOG_DIR / logfile

        if log_path.is_file():
            lines = log_path.read_text(errors="replace").splitlines()
            job_lines = lines

            if lines:
                result["latest_log"] = lines[-1][-500:]

            # Capture the encoder HandBrake actually reports in its log.
            for line in reversed(lines):
                match = re.search(r"Encoder:\s*(x26[45]|x265|x264)", line, re.IGNORECASE)
                if match:
                    result["encoding"]["encoder_reported"] = match.group(1).lower()
                    break
                match = re.search(r"H\.26[45]\s+\(lib(x26[45])\)", line, re.IGNORECASE)
                if match:
                    result["encoding"]["encoder_reported"] = match.group(1).lower()
                    break

            # ARM logs each source file as it enters the transcode queue.
            # HandBrake's own "task 1 of 1" is per-file progress, not the
            # position within the disc's full set of episodes.
            transcode_files = []
            for line in lines:
                match = re.search(
                    r"""Transcoding file (.+?) to (.+?)\s*$""",
                    line
                )
                if match:
                    source = match.group(1).strip().strip("'").strip('"')
                    destination = match.group(2).strip().strip("'").strip('"')
                    transcode_files.append((Path(source).name, Path(destination).name))

                match = re.search(
                    r"Processing track #(\d+) of (\d+)",
                    line
                )
                if match:
                    result["total_files"] = int(match.group(2))

            if transcode_files:
                result["current_file_number"] = len(transcode_files)
                result["current_file"] = transcode_files[-1][0]
            for line in reversed(lines):
                match = re.search(
                    r"Encoding: task (\d of \d), (\d{1,3}\.\d{2}) %.*?"
                    r"\((\d+\.\d+) fps, avg (\d+\.\d+) fps, ETA ([\dhms]*?)\)",
                    line
                )
                if match:
                    result["stage"] = f"HandBrake task {match.group(1)}"
                    result["progress"] = float(match.group(2))
                    result["fps"] = float(match.group(3))
                    result["eta"] = match.group(5)
                    break

                match = re.search(r"Processing track #(\d{1,2}) of (\d{1,2})", line)
                if match and result["current_title"] is None:
                    result["current_title"] = int(match.group(1))
                    result["total_titles"] = int(match.group(2))

    # Whole-disc ETA: while ripping, combine remaining MakeMKV time with
    # an encoding estimate learned from recent completed jobs. During
    # transcoding, HandBrake's current-file ETA is combined with the
    # average duration of completed files from this disc.
    def parse_arm_time(line):
        match = re.search(r"(\d{2}-\d{2}-\d{4} \d{2}:\d{2}:\d{2}) ARM:", line)
        if not match:
            return None
        try:
            return datetime.strptime(match.group(1), "%m-%d-%Y %H:%M:%S")
        except ValueError:
            return None

    def encode_durations(lines):
        durations = []
        pending_start = None
        for line in lines:
            if "Starting work at:" in line:
                match = re.search(r"Starting work at: (.+)$", line)
                if match:
                    try:
                        pending_start = datetime.strptime(match.group(1).strip(), "%a %b %d %H:%M:%S %Y")
                    except ValueError:
                        pending_start = None
            elif "Finished work at:" in line and pending_start:
                match = re.search(r"Finished work at: (.+)$", line)
                try:
                    finish = datetime.strptime(match.group(1).strip(), "%a %b %d %H:%M:%S %Y")
                    duration = (finish - pending_start).total_seconds()
                    if 0 < duration < 24 * 3600:
                        durations.append(duration)
                except ValueError:
                    pass
                pending_start = None
        return durations

    historical_encode = []
    try:
        history = sqlite3.connect(DB_PATH)
        history.row_factory = sqlite3.Row
        old_jobs = history.execute(
            "SELECT logfile FROM job WHERE job_id != ? AND status = 'success' ORDER BY job_id DESC LIMIT 5",
            (data["job_id"],)
        ).fetchall()
        history.close()
        for old_job in old_jobs:
            old_log = old_job["logfile"]
            if old_log and Path(old_log).name == old_log:
                old_path = ARM_LOG_DIR / old_log
                if old_path.is_file():
                    historical_encode.extend(encode_durations(
                        old_path.read_text(errors="replace").splitlines()
                    ))
    except (sqlite3.Error, OSError):
        pass

    current_encode_durations = encode_durations(job_lines)

    # Recover MakeMKV title durations from the current disc log for the
    # ripping/encoding workload split shown in the ETA card.
    all_rip_durations = []
    current_rip_start = None
    for line in job_lines:
        if "Ripping title " in line and " to '" in line:
            current_rip_start = parse_arm_time(line)
        elif "MakeMKV exits gracefully." in line and current_rip_start:
            finished = parse_arm_time(line)
            if finished:
                duration = (finished - current_rip_start).total_seconds()
                if 0 < duration < 4 * 3600:
                    all_rip_durations.append(duration)
            current_rip_start = None

    if status == "success":
        result["disc_eta_ripping_progress"] = 1
        result["disc_eta_encoding_progress"] = 1
        result["disc_eta_text"] = "Complete"
        result["disc_eta_detail"] = "Ripping and encoding finished"
    elif status == "fail":
        result["disc_eta_text"] = "Stopped"
        result["disc_eta_detail"] = "The job did not complete"
    elif status == "ripping":
        rip_starts = []
        rip_durations = []
        current_rip_start = None
        rip_count = 0
        for line in job_lines:
            if "Ripping title " in line and " to '" in line:
                rip_count += 1
                current_rip_start = parse_arm_time(line)
            elif "MakeMKV exits gracefully." in line and current_rip_start:
                finished = parse_arm_time(line)
                if finished:
                    duration = (finished - current_rip_start).total_seconds()
                    if 0 < duration < 4 * 3600:
                        rip_durations.append(duration)
                current_rip_start = None

        avg_rip = sum(rip_durations) / len(rip_durations) if rip_durations else None
        progress_fraction = None
        if progress_file.is_file():
            for line in reversed(progress_file.read_text(errors="replace").splitlines()):
                match = re.match(r"PRGV:(\d+),\d+,(\d+)", line)
                if match and int(match.group(2)):
                    progress_fraction = min(max(int(match.group(1)) / int(match.group(2)), 0), 1)
                    break

        total_rips = int(data.get("no_of_titles") or 0)
        if avg_rip and total_rips:
            current_remaining = avg_rip * (1 - (progress_fraction or 0))
            future_rips = max(total_rips - rip_count, 0)
            rip_remaining = current_remaining + future_rips * avg_rip
            rip_total_estimate = avg_rip * total_rips
            rip_elapsed_estimate = sum(rip_durations) + avg_rip * (progress_fraction or 0)
            result["disc_eta_ripping_progress"] = (
                min(max(rip_elapsed_estimate / rip_total_estimate, 0), 1)
                if rip_total_estimate > 0 else 0
            )
            avg_encode = (
                sum(historical_encode) / len(historical_encode)
                if historical_encode else None
            )
            expected_encode_files = max((result["total_files"] or total_rips) - 1, 0)
            if avg_encode:
                expected_encode_seconds = expected_encode_files * avg_encode
                result["disc_eta_ripping_seconds"] = round(avg_rip * total_rips)
                result["disc_eta_encoding_seconds"] = round(expected_encode_seconds)
                total_seconds = round(rip_remaining + expected_encode_seconds)
                result["disc_eta_seconds"] = total_seconds
                h, rem = divmod(total_seconds, 3600)
                result["disc_eta_text"] = f"{h}h {rem // 60:02d}m" if h else f"{rem // 60}m"
                result["disc_eta_detail"] = (
                    f"Includes approx. {round(rip_remaining/60)}m ripping + "
                    f"{expected_encode_files} estimated encodes using recent job averages"
                )
            else:
                result["disc_eta_text"] = "Calibrating"
                result["disc_eta_detail"] = "Ripping estimate available; waiting for historical encode timings"
        else:
            result["disc_eta_text"] = "Calibrating"
            result["disc_eta_detail"] = "Learning average MakeMKV title duration"
    elif status == "transcoding":
        eta_match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", result["eta"] or "")
        current_eta = None
        if eta_match and any(eta_match.groups()):
            hh, mm, ss = (int(v or 0) for v in eta_match.groups())
            current_eta = hh * 3600 + mm * 60 + ss
        avg_encode = (
            sum(current_encode_durations) / len(current_encode_durations)
            if current_encode_durations else
            (sum(historical_encode) / len(historical_encode) if historical_encode else None)
        )
        remaining_files = (
            max((result["total_files"] or 0) - (result["current_file_number"] or 0), 0)
            if result["total_files"] is not None else None
        )
        if current_eta is not None and avg_encode is not None and remaining_files is not None:
            completed_encode_seconds = sum(current_encode_durations)
            # Estimate the elapsed portion of the current encode from its
            # average duration minus HandBrake's live remaining ETA.
            current_elapsed_estimate = max(avg_encode - current_eta, 0)
            encode_elapsed_seconds = completed_encode_seconds + current_elapsed_estimate
            encode_total_estimate = (
                completed_encode_seconds + avg_encode + remaining_files * avg_encode
            )
            result["disc_eta_ripping_seconds"] = round(sum(all_rip_durations)) if all_rip_durations else None
            result["disc_eta_ripping_progress"] = 1 if all_rip_durations else 0
            result["disc_eta_encoding_seconds"] = round(encode_total_estimate)
            result["disc_eta_encoding_progress"] = (
                min(max(encode_elapsed_seconds / encode_total_estimate, 0), 1)
                if encode_total_estimate > 0 else 0
            )
            total_seconds = round(current_eta + remaining_files * avg_encode)
            result["disc_eta_seconds"] = total_seconds
            h, rem = divmod(total_seconds, 3600)
            result["disc_eta_text"] = f"{h}h {rem // 60:02d}m" if h else f"{rem // 60}m"
            result["disc_eta_detail"] = (
                f"Encoding · current file ETA plus {remaining_files} queued file(s); "
                f"average based on {len(current_encode_durations)} completed file(s)"
            )
        else:
            result["disc_eta_text"] = "Calibrating"
            result["disc_eta_detail"] = "Waiting for reliable HandBrake timing data"
    elif status == "waiting_transcode":
        result["disc_eta_text"] = "Queued"
        result["disc_eta_detail"] = "Waiting for encoding to begin"

    return jsonify(result)

# CPU monitoring
import threading

cpu_lock = threading.Lock()
previous_cpu_stats = {}


def read_cpu_stats():
    stats = {}

    with open("/proc/stat") as f:
        for line in f:
            parts = line.split()

            if not parts or not (
                parts[0] == "cpu" or parts[0].startswith("cpu")
                and parts[0][3:].isdigit()
            ):
                continue

            stats[parts[0]] = [int(value) for value in parts[1:]]

    return stats


def calculate_cpu_usage(current, previous):
    if previous is None:
        return None

    total_current = sum(current)
    total_previous = sum(previous)

    idle_current = current[3] + (current[4] if len(current) > 4 else 0)
    idle_previous = previous[3] + (previous[4] if len(previous) > 4 else 0)

    total_delta = total_current - total_previous
    idle_delta = idle_current - idle_previous

    if total_delta <= 0:
        return 0.0

    return round((total_delta - idle_delta) / total_delta * 100, 1)


@app.route("/api/cpu")
def cpu_monitor():
    global previous_cpu_stats

    current_stats = read_cpu_stats()

    with cpu_lock:
        overall = calculate_cpu_usage(
            current_stats.get("cpu"),
            previous_cpu_stats.get("cpu")
        )

        cores = {}

        for cpu in range(8):
            key = f"cpu{cpu}"
            cores[key] = calculate_cpu_usage(
                current_stats.get(key),
                previous_cpu_stats.get(key)
            )

        previous_cpu_stats = current_stats

    temperatures = {}

    for hwmon in Path("/sys/class/hwmon").glob("hwmon*"):
        try:
            if (hwmon / "name").read_text().strip() != "coretemp":
                continue

            device_name = (hwmon / "device").resolve().name
            package = int(device_name.split(".")[-1])

            readings = []

            for sensor in hwmon.glob("temp*_input"):
                readings.append(int(sensor.read_text().strip()) / 1000)

            if readings:
                temperatures[package] = round(
                    sum(readings) / len(readings), 1
                )

        except (OSError, ValueError, IndexError):
            continue

    return jsonify({
        "overall": overall,
        "cores": cores,
        "temperatures": temperatures
    })

if __name__ == "__main__":
    app.run(host=os.environ.get("ARM_CONTROL_HOST", "0.0.0.0"), port=int(os.environ.get("ARM_CONTROL_PORT", "5000")))

[executed on device: xservedebian (7dabf580-a1e8-4fda-9dc0-ee8eeab751c9)]