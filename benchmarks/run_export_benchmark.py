"""Run isolated Blender processes and sample export RSS from outside the GIL."""
import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time


def rss_mib(pid):
    try:
        return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2**20
    except (FileNotFoundError, ProcessLookupError):
        return 0.0


def read_events(reader):
    while True:
        position = reader.tell()
        line = reader.readline()
        if not line.endswith("\n"):
            reader.seek(position)
            return
        yield json.loads(line)


def run_case(args, count, profile, fmt, repeat):
    name = f"{profile}-{count}-{fmt}-{repeat}"
    with tempfile.TemporaryDirectory(prefix=name + "-", dir=args.scratch) as work:
        work = Path(work) / "case"
        work.mkdir(parents=True)
        (work / "events.jsonl").touch()
        log_path = args.results / (name + ".log")
        command = [str(args.blender), "-b", "--factory-startup", "--threads", str(args.threads),
                   "--python-exit-code", "1", "-P", str(Path(__file__).with_name("export_worker.py")),
                   "--", "--objects", str(count), "--profile", profile, "--format", fmt, "--work", str(work)]
        peak = 0.0
        stage_peaks = defaultdict(float)
        active = []
        child_pids = set()
        with log_path.open("w") as log, (work / "events.jsonl").open() as reader:
            environment = dict(os.environ)
            environment.pop("EZY_TEXTURE_WORKER", None)
            if args.backend == "GO":
                environment["EZY_TEXTURE_WORKER"] = str(args.worker.resolve())
            process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, env=environment)
            started = time.monotonic()
            while True:
                for event in read_events(reader):
                    if event["event"] == "begin":
                        active.append(event["stage"])
                    elif event["event"] == "end":
                        assert active.pop() == event["stage"]
                    elif event["event"] == "child":
                        child_pids.add(event["pid"])
                rss = rss_mib(process.pid) + sum(rss_mib(pid) for pid in child_pids)
                if "export_total" in active:
                    peak = max(peak, rss)
                    for stage in active:
                        stage_peaks[stage] = max(stage_peaks[stage], rss)
                code = process.poll()
                if code is not None:
                    break
                if time.monotonic() - started > args.timeout:
                    process.kill()
                    process.wait()
                    raise TimeoutError(f"{name} exceeded {args.timeout}s, see {log_path}")
                time.sleep(0.01)
        if code:
            raise RuntimeError(f"{name} failed ({code}), see {log_path}")
        result = json.loads((work / "result.json").read_text())
        result.update(repeat=repeat, export_peak_rss_mib=max(peak, result["baseline_rss_mib"]),
                      stage_peak_rss_mib=dict(stage_peaks))
        print(f'{name}: {result["timings"]["export_total"]["inclusive_s"]:.3f}s, '
              f'{result["export_peak_rss_mib"]:.1f} MiB, validated={result["validated"]}', flush=True)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blender", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, default=Path(tempfile.gettempdir()))
    parser.add_argument("--counts", type=int, nargs="+", default=[1000, 5000, 10000])
    parser.add_argument("--profiles", nargs="+", default=["shared4k", "shared8k", "udim4k"])
    parser.add_argument("--formats", nargs="+", default=["FBX", "GLTF"])
    parser.add_argument("--backend", choices=("BLENDER", "GO"), default="BLENDER")
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()
    if args.repeats < 1 or args.threads < 1 or args.timeout < 1 or any(n < 1 for n in args.counts):
        parser.error("counts, repeats, threads and timeout must be positive")
    if args.backend == "GO" and (args.worker is None or not args.worker.is_file()):
        parser.error("--backend GO requires an existing --worker executable")
    args.blender = args.blender.resolve()
    args.results.mkdir(parents=True, exist_ok=True)
    exporter_path = Path(__file__).resolve().parents[1] / "ezy_quik_expoter.py"
    metadata = dict(
                    backend=args.backend, rss_scope="blender_and_workers",
                    worker_sha256=hashlib.sha256(args.worker.read_bytes()).hexdigest() if args.backend == "GO" else None,
                    exporter_sha256=hashlib.sha256(exporter_path.read_bytes()).hexdigest(),
                    git_dirty=bool(subprocess.check_output(["git", "status", "--porcelain"], text=True)),
                    platform=platform.platform(), cpu=platform.processor(),
                    logical_cpus=os.cpu_count(), threads=args.threads, sample_interval_s=0.01,
                    git_commit=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                    command_line=sys.argv, fixture="Linked cubes, one material, one albedo (UDIM has two tiles)",
                    memory_limit_bytes=Path("/sys/fs/cgroup/memory.max").read_text().strip())
    results = []
    if args.resume and (args.results / "results.json").exists():
        previous = json.loads((args.results / "results.json").read_text())
        assert previous["metadata"]["git_commit"] == metadata["git_commit"]
        assert previous["metadata"]["threads"] == args.threads
        assert previous["metadata"].get("backend", "BLENDER") == args.backend
        assert previous["metadata"].get("rss_scope") == metadata["rss_scope"]
        assert previous["metadata"].get("worker_sha256") == metadata["worker_sha256"]
        assert previous["metadata"].get("exporter_sha256") == metadata["exporter_sha256"], "Exporter changed since previous run"
        results = previous["runs"]
        for result in results:
            result.setdefault("export_success", result["validated"])
            result.setdefault("textures_validated", result["validated"])
    completed = {(r["objects"], r["profile"], r["format"], r["repeat"]) for r in results}
    for count in args.counts:
        for profile in args.profiles:
            for fmt in args.formats:
                if profile == "udim4k" and fmt == "FBX":
                    print(f"Skipping {profile}-{count}-{fmt}: use glTF for UDIM models.", flush=True)
                    continue
                for repeat in range(args.repeats):
                    if (count, profile, fmt, repeat) in completed:
                        continue
                    results.append(run_case(args, count, profile, fmt, repeat))
                    (args.results / "results.json").write_text(json.dumps(dict(metadata=metadata, runs=results), indent=2))
    groups = defaultdict(list)
    for result in results:
        groups[result["profile"], result["objects"], result["format"]].append(result)
    rows = ["profile,objects,format,repeats,successes,total_median_s,total_min_s,total_max_s,peak_rss_max_mib,baseline_rss_median_mib,collection_median_s,resize_median_s,image_save_median_s,model_encoder_median_s"]
    for (profile, count, fmt), runs in groups.items():
        def median(stage):
            return statistics.median(r["timings"].get(stage, {}).get("inclusive_s", 0.0) for r in runs)
        total = [r["timings"]["export_total"]["inclusive_s"] for r in runs]
        values = [profile, count, fmt, len(runs), sum(r["validated"] for r in runs), statistics.median(total), min(total), max(total),
                  max(r["export_peak_rss_mib"] for r in runs), statistics.median(r["baseline_rss_mib"] for r in runs),
                  median("image_collection"), median("resize"), median("image_save"), median("model_encoder")]
        rows.append(",".join(f"{value:.4f}" if isinstance(value, float) else str(value) for value in values))
    (args.results / "summary.csv").write_text("\n".join(rows) + "\n")


if __name__ == "__main__":
    main()
