# Changelog

## 1.2.1

- Fix pipeline workload estimates and overall progress when ARM's logged track total already excludes skipped titles.
- Keep Active Jobs encode totals and pipeline remaining-encode counts consistent.


## 1.2.0

- Add process-aware job status detection to identify stale ARM database entries without modifying ARM state.
- Rework Active Jobs into separate ripping and scrollable encoding queue columns.
- Restore per-job HandBrake progress bars, FPS, ETA and completed/remaining encode counts.
- Add whole-pipeline progress and estimated finish based on measured MakeMKV title and HandBrake encode durations.
- Show workload counts for discs, ripping, waiting and encoding, with conditional phase colour coding.
- Improve cumulative whole-disc ripping progress across individual MakeMKV titles.
- Refine dashboard layout, section ordering, typography and status presentation.

## 1.1.0

- Add whole-disc remaining-time estimation across MakeMKV ripping and HandBrake transcoding.
- Add separate ripping and encoding phase progress indicators.
- Improve current activity reporting and per-file disc progress.
- Add CPU utilisation and processor temperature monitoring for both Xeon packages and their cores.
- Update the browser dashboard layout, responsive presentation and status styling.
- Keep the dashboard read-only with respect to ARM jobs and media processing.
