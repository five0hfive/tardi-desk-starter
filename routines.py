"""Read-only routines for Tardi Desk. Reports are written locally."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile

LABELS = {
    "clutter": "Run Clutter Check",
    "scan": "Deep Malware Scan",
    "ssd": "What Ate My SSD?",
}
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "tardi-desk-starter"


def save(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(data)
            file.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def downloads():
    if shutil.which("xdg-user-dir"):
        result = subprocess.run(["xdg-user-dir", "DOWNLOAD"], capture_output=True, text=True, timeout=5)
        path = Path(result.stdout.strip()).expanduser()
        if result.returncode == 0 and path.is_absolute() and path != Path.home():
            return path
    return Path.home() / "Downloads"


def clutter(root):
    cutoff = datetime.now().timestamp() - 30 * 86400
    installers = (".iso", ".appimage", ".deb", ".rpm", ".pkg.tar.zst", ".msi", ".exe")
    hits = []
    skipped = 0
    for file in root.iterdir():
        try:
            s = file.lstat()
        except OSError:
            skipped += 1
            continue
        if not stat.S_ISREG(s.st_mode):
            continue
        reasons = []
        if s.st_size >= 1_000_000_000:
            reasons.append("at least 1 GB")
        if file.name.lower().endswith(installers) and s.st_mtime < cutoff:
            reasons.append("installer older than 30 days")
        if reasons:
            hits.append(f"{file.name!r} ({s.st_size:,} bytes): {', '.join(reasons)}")
    return f"Folder: {root}\nTop-level files only. Nothing deleted. Skipped: {skipped}.\n\n" + (
        "\n".join(sorted(hits)) if hits else "No matching review candidates."
    )


def disk(root, baseline):
    result = subprocess.run(["du", "-x", "-B1", "--max-depth=1", "--null", "--", str(root)],
                            capture_output=True, timeout=3600)
    current = {}
    for entry in result.stdout.split(b"\0"):
        if b"\t" in entry:
            size, name = entry.split(b"\t", 1)
            current[os.fsdecode(name)] = int(size)
    if not current:
        raise RuntimeError("No directory sizes could be read.")
    if result.returncode:
        return "Some paths could not be read. The previous baseline was not replaced.\n" + result.stderr.decode(errors="replace")[:8000]
    prior = json.loads(baseline.read_text()) if baseline.exists() else {}
    available = shutil.disk_usage(root).free
    rows = current.keys() | (prior.get("sizes", {}).keys() if prior.get("root") == str(root) else set())
    old_sizes = prior.get("sizes", {})
    comparable = prior.get("root") == str(root) and prior.get("device") == root.stat().st_dev
    report = [f"Root: {root} (same filesystem only).", f"Free space now: {available:,} bytes."]
    if comparable:
        report.append(f"Free space change: {available - prior['free']:+,} bytes.")
        changes = sorted(((current.get(p, 0) - old_sizes.get(p, 0), p) for p in rows if p != str(root)),
                         key=lambda r: abs(r[0]), reverse=True)
        report.extend(f"{change:+,} bytes: {p!r}" for change, p in changes[:20] if change)
    else:
        report.append("First run on this filesystem: baseline saved. Run again to see changes.")
    save(baseline, json.dumps({"root": str(root), "device": root.stat().st_dev, "free": available, "sizes": current}))
    return "\n".join(report)


def scan(root, report):
    if not shutil.which("clamscan"):
        raise RuntimeError("Install ClamAV and its signature updater, then update the signatures before scanning.")
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(["clamscan", "--recursive", "--infected", "--cross-fs=no", "--follow-dir-symlinks=0",
                                 "--follow-file-symlinks=0", "--", str(root)], stdout=output, stderr=subprocess.STDOUT)
        output.seek(0)
        log = output.read(1024 * 1024).decode(errors="replace")
        output.seek(0, os.SEEK_END)
        truncated = output.tell() > 1024 * 1024
    outcome = {0: "No detections reported", 1: "Detections reported; no files were removed"}.get(
        result.returncode, "Scan did not complete successfully")
    save(report, f"{outcome}.\nScope: {root}, same filesystem only, current-user access and ClamAV limits apply.\n"
         f"Signatures are managed by your system. No files quarantined or deleted.\n\n{log}"
         + ("\n[Output truncated at 1 MiB.]" if truncated else ""))
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("routine", choices=LABELS)
    parser.add_argument("--root", type=Path, help="Override the default folder to scan or inspect.")
    args = parser.parse_args()
    default_root = downloads() if args.routine == "clutter" else Path.home()
    root = (args.root or default_root).expanduser().resolve(strict=True)
    if not root.is_dir():
        parser.exit(1, "The selected root is not a folder.\n")
    report = STATE / f"{args.routine}.txt"
    try:
        if args.routine == "scan":
            print(scan(root, report))
        else:
            body = clutter(root) if args.routine == "clutter" else disk(root, STATE / "ssd-baseline.json")
            save(report, f"{LABELS[args.routine]} | {datetime.now().astimezone().isoformat()}\n\n{body}\n")
        print(f"Report: {report}")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
