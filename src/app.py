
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


def arm_process_running(pid):
    """Return True only when the recorded PID is the ARM ripper process."""
    try:
        pid = int(pid)
        if pid <= 1:
            return False
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode(errors="replace")
        return "/opt/arm/arm/ripper/main.py" in cmdline
    except (OSError, TypeError, ValueError):
        return False


def effective_job_status(job):
    """Correct stale active DB states without changing ARM's database."""
    status = (job.get("status") or "unknown").lower()
    if status in {"ripping", "info", "waiting", "waiting_transcode", "transcoding"}:
        if not arm_process_running(job.get("pid")):
            return "stale"
    return status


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
       stop_time, no_of_titles, errors, logfile, path, pid
        FROM job
        ORDER BY job_id DESC
        LIMIT 10
    """).fetchall()

    connection.close()

    result = []
    for row in rows:
        job = dict(row)
        job["arm_status"] = job.get("status")
        job["status"] = effective_job_status(job)
        if job["status"] == "stale":
            job["status_detail"] = "ARM process is no longer running"
        result.append(job)
    return jsonify(result)



@app.route("/api/active-jobs")
def active_jobs():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    rows = connection.execute("""
        SELECT job_id, title, status, start_time, logfile, path, no_of_titles, pid
        FROM job
        WHERE stop_time IS NULL AND status NOT IN ('success', 'fail')
        ORDER BY job_id DESC
        LIMIT 20
    """).fetchall()
    connection.close()

    items = []
    for row in rows:
        job = dict(row)
        status = effective_job_status(job)
        item = {
            "job_id": job["job_id"],
            "title": job.get("title") or "Unknown disc",
            "status": status,
            "activity": {
                "ripping": "Ripping",
                "transcoding": "Encoding",
                "waiting_transcode": "Queued for encoding",
                "info": "Scanning disc",
                "waiting": "Waiting",
            }.get(status, status.replace("_", " ").title()),
            "progress": None,
            "detail": "",
            "current_file": None,
            "fps": None,
            "eta": None,
            "status_detail": "ARM process is no longer running" if status == "stale" else None,
        }

        logfile = job.get("logfile")
        lines = []
        if logfile and Path(logfile).name == logfile:
            log_path = ARM_LOG_DIR / logfile
            if log_path.is_file():
                try:
                    lines = log_path.read_text(errors="replace").splitlines()
                except OSError:
                    pass

        skipped_tracks = sum(
            1 for line in lines
            if "Skipping" in line and "greater than maximum length" in line
        )
        encode_total = max(int(job.get("no_of_titles") or 0) - skipped_tracks, 0)
        encode_completed = 0
        encode_started = None
        for line in lines:
            start_match = re.search(r"Starting work at: (.+)$", line)
            if start_match:
                encode_started = start_match.group(1).strip()
                continue
            finish_match = re.search(r"Finished work at: (.+)$", line)
            if finish_match and encode_started:
                encode_completed += 1
                encode_started = None
        item["encode_completed"] = min(encode_completed, encode_total)
        item["encode_total"] = encode_total
        item["encode_remaining"] = max(encode_total - item["encode_completed"], 0)

        if status == "ripping":
            # MakeMKV's PRGV file resets to zero for every title. Convert
            # that per-title value into cumulative whole-disc progress.
            title_number = None
            title_total = int(job.get("no_of_titles") or 0)
            for line in lines:
                track_match = re.search(r"Processing track #(\d+) of (\d+)", line)
                if track_match:
                    title_number = int(track_match.group(1))
                    title_total = int(track_match.group(2))

            title_fraction = 0.0
            progress_file = ARM_LOG_DIR / "progress" / f'{job["job_id"]}.log'
            if progress_file.is_file():
                try:
                    for line in reversed(progress_file.read_text(errors="replace").splitlines()):
                        match = re.match(r"PRGV:(\d+),\d+,(\d+)", line)
                        if match and int(match.group(2)):
                            title_fraction = min(max(int(match.group(1)) / int(match.group(2)), 0), 1)
                            break
                except OSError:
                    pass

            if title_number and title_total > 0:
                item["progress"] = round(
                    min(max(((title_number - 1 + title_fraction) / title_total) * 100, 0), 100), 1
                )
                item["detail"] = f"MakeMKV · Title {title_number} of {title_total} · Reading disc"
            else:
                item["progress"] = round(title_fraction * 100, 1) if title_fraction else None
                item["detail"] = "MakeMKV · Reading disc"
        elif status == "transcoding":
            for line in lines:
                match = re.search(r"Transcoding file (.+?) to (.+?)\s*$", line)
                if match:
                    item["current_file"] = Path(match.group(1).strip().strip("'").strip('"')).name
            for line in reversed(lines):
                match = re.search(
                    r"Encoding: task (\d of \d), (\d{1,3}\.\d{2}) %.*?"
                    r"\((\d+\.\d+) fps, avg (\d+\.\d+) fps, ETA ([\dhms]*?)\)",
                    line
                )
                if match:
                    item["progress"] = float(match.group(2))
                    item["fps"] = float(match.group(3))
                    item["eta"] = match.group(5) or None
                    break
            item["detail"] = "HandBrake · " + (item["current_file"] or "Preparing encode")
            if item["fps"] is not None:
                item["detail"] += f' · {item["fps"]} FPS'
            if item["eta"]:
                item["detail"] += f' · ETA {item["eta"]}'
        elif status == "waiting_transcode":
            item["detail"] = "Waiting for an encoding slot"
        elif status == "info":
            item["detail"] = "MakeMKV · Scanning disc"
        elif status == "stale":
            item["activity"] = "Stale · process stopped"
            item["detail"] = "ARM still records this job as active, but its ripper process is no longer running."
        else:
            item["detail"] = "ARM job in progress"

        items.append(item)

    return jsonify({
        "jobs": items,
        "ripping": sum(1 for x in items if x["status"] == "ripping"),
        "encoding": sum(1 for x in items if x["status"] == "transcoding"),
        "queued": sum(1 for x in items if x["status"] == "waiting_transcode"),
        "stale": sum(1 for x in items if x["status"] == "stale"),
    })



@app.route("/api/workload")
def workload():
    """Estimate when the current ARM pipeline will finish.

    HandBrake is treated as a single-file queue. Ripping can overlap the
    current encode; the next disc's encodes are assumed to start after its
    rip completes. Estimates use completed jobs' measured timings.
    """
    def parse_arm_time(line):
        match = re.search(r"(\d{2}-\d{2}-\d{4} \d{2}:\d{2}:\d{2}) ARM:", line)
        if not match:
            return None
        try:
            return datetime.strptime(match.group(1), "%m-%d-%Y %H:%M:%S")
        except ValueError:
            return None

    def parse_encode_durations(lines):
        values = []
        start = None
        for line in lines:
            match = re.search(r"Starting work at: (.+)$", line)
            if match:
                try:
                    start = datetime.strptime(match.group(1).strip(), "%a %b %d %H:%M:%S %Y")
                except ValueError:
                    start = None
                continue
            match = re.search(r"Finished work at: (.+)$", line)
            if match and start:
                try:
                    finish = datetime.strptime(match.group(1).strip(), "%a %b %d %H:%M:%S %Y")
                    seconds = (finish - start).total_seconds()
                    if 60 < seconds < 6 * 3600:
                        values.append(seconds)
                except ValueError:
                    pass
                start = None
        return values

    def parse_rip_durations(lines):
        values = []
        start = None
        for line in lines:
            if "Ripping title " in line and " to '" in line:
                start = parse_arm_time(line)
            elif "MakeMKV exits gracefully." in line and start:
                finish = parse_arm_time(line)
                if finish:
                    seconds = (finish - start).total_seconds()
                    if 30 < seconds < 4 * 3600:
                        values.append(seconds)
                start = None
        return values

    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    rows = connection.execute("""
        SELECT job_id, title, status, no_of_titles, logfile, pid
        FROM job
        WHERE stop_time IS NULL AND status NOT IN ('success', 'fail')
        ORDER BY job_id
    """).fetchall()
    history = connection.execute("""
        SELECT logfile FROM job
        WHERE status = 'success'
        ORDER BY job_id DESC LIMIT 8
    """).fetchall()
    connection.close()

    encode_history, rip_history = [], []
    for row in history:
        name = row["logfile"]
        if name and Path(name).name == name:
            path = ARM_LOG_DIR / name
            if path.is_file():
                try:
                    lines = path.read_text(errors="replace").splitlines()
                    encode_history.extend(parse_encode_durations(lines))
                    rip_history.extend(parse_rip_durations(lines))
                except OSError:
                    pass

    avg_encode = sum(encode_history) / len(encode_history) if encode_history else None
    avg_rip = sum(rip_history) / len(rip_history) if rip_history else None

    current_encode_remaining = 0
    future_encode_files = 0
    rip_remaining = 0
    encode_total_count = 0
    encode_completed_count = 0
    pipeline_total_work = 0.0
    pipeline_completed_work = 0.0
    estimates = []
    calibrating = []

    for row in rows:
        if effective_job_status(dict(row)) == "stale":
            continue
        name = row["logfile"]
        lines = []
        if name and Path(name).name == name:
            path = ARM_LOG_DIR / name
            if path.is_file():
                try:
                    lines = path.read_text(errors="replace").splitlines()
                except OSError:
                    pass

        status = (row["status"] or "").lower()
        total_titles = int(row["no_of_titles"] or 0)
        processed_tracks = []
        skipped_tracks = 0
        for line in lines:
            match = re.search(r"Processing track #(\d+) of (\d+)", line)
            if match:
                processed_tracks.append((int(match.group(1)), int(match.group(2))))
            if "Skipping" in line and "greater than maximum length" in line:
                skipped_tracks += 1

        if processed_tracks:
            current_title, logged_total = processed_tracks[-1]
            # The Processing track log reports the effective track count after
            # ARM's title filtering. Do not subtract skipped tracks a second time.
            total_titles = logged_total
            skipped_tracks = 0
        else:
            current_title = 0

        rip_count = sum(1 for line in lines if "Ripping title " in line and " to '" in line)
        completed_encodes = len(parse_encode_durations(lines))
        encode_total_count += max(total_titles - skipped_tracks, 0)
        encode_completed_count += completed_encodes
        encode_starts = sum(1 for line in lines if "Starting work at:" in line)
        active_encode = status == "transcoding" and encode_starts > completed_encodes

        # Build a duration-weighted overall progress estimate across both
        # phases: completed/active encodes plus ripped/current/future titles.
        expected_files_for_job = max(total_titles - skipped_tracks, 0)
        if avg_encode is not None:
            pipeline_total_work += expected_files_for_job * avg_encode
            pipeline_completed_work += min(completed_encodes, expected_files_for_job) * avg_encode
        current_eta = None
        if active_encode:
            for line in reversed(lines):
                match = re.search(
                    r"Encoding: task \d of \d, ([\d.]+) %.*?ETA ([\dhms]*?)\)",
                    line
                )
                if match:
                    raw = match.group(2)
                    parts = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", raw)
                    if parts and any(parts.groups()):
                        h, m, sec = (int(x or 0) for x in parts.groups())
                        current_eta = h * 3600 + m * 60 + sec
                    progress_match = re.search(r"Encoding: task \d of \d, ([\d.]+) %", line)
                    if progress_match and avg_encode is not None:
                        pipeline_completed_work += min(max(float(progress_match.group(1)), 0), 100) / 100 * avg_encode
                    break

        if status == "transcoding":
            # ARM can leave a job marked as transcoding after a DB lock or
            # while it waits for the single HandBrake slot. Only trust an ETA
            # when that job's log is actively being updated.
            log_is_fresh = False
            if name and Path(name).name == name:
                try:
                    log_is_fresh = (datetime.now().timestamp() - (ARM_LOG_DIR / name).stat().st_mtime) < 180
                except OSError:
                    pass

            if current_eta is not None and log_is_fresh:
                current_encode_remaining += current_eta
                expected_files = max(total_titles - skipped_tracks, completed_encodes + 1)
                remaining_files = max(expected_files - completed_encodes - 1, 0)
            else:
                # Stale status / waiting job: none of its remaining files is
                # currently consuming the HandBrake slot.
                expected_files = max(total_titles - skipped_tracks, completed_encodes)
                remaining_files = max(expected_files - completed_encodes, 0)

            if remaining_files and avg_encode is None:
                calibrating.append("encoding history")
            elif avg_encode:
                current_encode_remaining += remaining_files * avg_encode

        elif status == "ripping":
            if avg_rip is None or total_titles <= 0 or current_title <= 0:
                calibrating.append("MakeMKV title timing history")
                continue
            progress_fraction = 0.0
            progress_path = ARM_LOG_DIR / "progress" / f'{row["job_id"]}.log'
            if progress_path.is_file():
                try:
                    for line in reversed(progress_path.read_text(errors="replace").splitlines()):
                        match = re.match(r"PRGV:(\d+),\d+,(\d+)", line)
                        if match and int(match.group(2)):
                            progress_fraction = min(max(int(match.group(1)) / int(match.group(2)), 0), 1)
                            break
                except OSError:
                    pass
            remaining_titles = max(total_titles - skipped_tracks - current_title + 1, 0)
            if avg_rip is not None:
                pipeline_total_work += max(total_titles - skipped_tracks, 0) * avg_rip
                pipeline_completed_work += max(current_title - 1, 0) * avg_rip
                pipeline_completed_work += progress_fraction * avg_rip
            rip_remaining += max(avg_rip * (1 - progress_fraction), 0)
            rip_remaining += max(remaining_titles - 1, 0) * avg_rip
            expected_files = max(total_titles - skipped_tracks, 0)
            future_encode_files += max(expected_files, 0)
            if avg_encode is None and expected_files:
                calibrating.append("encoding history")
        elif status == "waiting_transcode":
            expected_files = max(total_titles - skipped_tracks, 0)
            future_encode_files += expected_files
            if avg_encode is None and expected_files:
                calibrating.append("encoding history")

    if not rows:
        return jsonify({
            "ready": True, "seconds": 0, "text": "Complete",
            "detail": "No active or queued ARM jobs"
        })

    if calibrating:
        return jsonify({
            "ready": False, "seconds": None, "text": "Calibrating",
            "encode_completed": encode_completed_count,
            "encode_total": encode_total_count,
            "encode_remaining": max(encode_total_count - encode_completed_count, 0),
            "progress_percent": round(min(max(pipeline_completed_work / pipeline_total_work * 100, 0), 100), 1) if pipeline_total_work > 0 else None,
            "detail": "Need " + ", ".join(sorted(set(calibrating))) + " for a reliable estimate"
        })

    future_encode_seconds = future_encode_files * (avg_encode or 0)
    # Existing HandBrake work and disc ripping proceed concurrently. Once
    # both are finished, the newly ripped disc's encodes run sequentially.
    total_seconds = max(current_encode_remaining, rip_remaining) + future_encode_seconds
    total_seconds = max(int(total_seconds), 0)
    hours, remainder = divmod(total_seconds, 3600)
    minutes = remainder // 60
    if hours:
        text_value = f"{hours}h {minutes:02d}m"
    elif minutes:
        text_value = f"{minutes}m"
    else:
        text_value = f"{remainder}s"

    detail_parts = []
    if avg_encode:
        detail_parts.append(f"~{round(avg_encode / 60)}m per encode from {len(encode_history)} completed files")
    if avg_rip:
        detail_parts.append(f"~{round(avg_rip / 60)}m per rip from {len(rip_history)} completed titles")
    detail_parts.append("assumes one HandBrake encode at a time")
    return jsonify({
        "ready": True, "seconds": total_seconds, "text": text_value,
        "encode_completed": encode_completed_count,
        "encode_total": encode_total_count,
        "encode_remaining": max(encode_total_count - encode_completed_count, 0),
        "progress_percent": round(min(max(pipeline_completed_work / pipeline_total_work * 100, 0), 100), 1) if pipeline_total_work > 0 else None,
        "detail": " · ".join(detail_parts)
    })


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