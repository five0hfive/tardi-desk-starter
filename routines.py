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
def xdg_directory(name, default):
    root = Path(os.environ.get(name, ""))
    return root if root.is_absolute() else Path.home() / default


STATE = xdg_directory("XDG_STATE_HOME", ".local/state") / "tardi-desk-starter"


class IncompleteRoutine(RuntimeError):
    """The report is useful, but the operation did not complete successfully."""


def file_stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def save(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.replace(temporary, path)
            # Sample this exact open file, not a path another run can replace.
            return file_stamp(os.fstat(file.fileno()))
        finally:
            temporary.unlink(missing_ok=True)


def downloads():
    home = Path.home()
    if shutil.which("xdg-user-dir"):
        try:
            result = subprocess.run(["xdg-user-dir", "DOWNLOAD"], capture_output=True, text=True,
                                    errors="surrogateescape", timeout=5)
            path = Path(result.stdout.strip())
            if (result.returncode == 0 and path.is_absolute() and path.is_dir()
                    and path.resolve() != home.resolve()):
                return path
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
            pass
    return home / "Downloads"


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
    report = f"Folder: {str(root)!r}\nTop-level files only. Nothing deleted. Skipped: {skipped}.\n\n" + (
        "\n".join(sorted(hits)) if hits else "No matching review candidates."
    )
    if skipped:
        raise IncompleteRoutine("Some files could not be checked.\n" + report)
    return report


def baseline_data(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (UnicodeError, ValueError):
        data = None
    if (not isinstance(data, dict) or not isinstance(data.get("root"), str)
            or not isinstance(data.get("sizes"), dict)
            or any(type(data.get(k)) is not int or data[k] < 0 for k in ("free", "device"))
            or any(type(v) is not int or v < 0 for v in data["sizes"].values())):
        raise IncompleteRoutine("The previous SSD baseline could not be read and was not replaced. "
                                "Move the baseline file aside and run again to start a new one.")
    return data


def disk(root, baseline):
    result = subprocess.run(["du", "-x", "-B1", "--max-depth=1", "--null", "--", str(root)],
                            capture_output=True, timeout=3600)
    current = {}
    for entry in result.stdout.split(b"\0"):
        if b"\t" in entry:
            size, name = entry.split(b"\t", 1)
            current[os.fsdecode(name)] = int(size)
    if result.returncode or not current:
        raise IncompleteRoutine("Some paths could not be read. The previous baseline was not replaced.\n"
                                + result.stderr.decode(errors="replace")[:8000])
    prior = baseline_data(baseline)
    available = shutil.disk_usage(root).free
    device = root.stat().st_dev
    old_sizes = prior.get("sizes", {})
    comparable = prior.get("root") == str(root) and prior.get("device") == device
    report = [f"Root: {str(root)!r} (same filesystem only).", f"Free space now: {available:,} bytes."]
    if comparable:
        report.append(f"Free space change: {available - prior['free']:+,} bytes.")
        rows = current.keys() | old_sizes.keys()
        changes = sorted(((current.get(p, 0) - old_sizes.get(p, 0), p) for p in rows if p != str(root)),
                         key=lambda r: (-abs(r[0]), r[1]))
        report.extend(f"{change:+,} bytes: {p!r}" for change, p in changes[:20] if change)
    else:
        report.append("First run on this filesystem: baseline saved. Run again to see changes.")
    save(baseline, json.dumps({"root": str(root), "device": device, "free": available, "sizes": current}))
    return "\n".join(report)


def scan(root, report):
    if not shutil.which("clamscan"):
        raise IncompleteRoutine("Scan did not complete successfully. Install ClamAV and its signature updater, "
                                "then update the signatures before scanning.")
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(["clamscan", "--recursive", "--infected", "--cross-fs=no", "--follow-dir-symlinks=0",
                                 "--follow-file-symlinks=0", "--", str(root)], stdout=output, stderr=subprocess.STDOUT)
        output.seek(0)
        log = output.read(1024 * 1024).decode(errors="replace")
        output.seek(0, os.SEEK_END)
        truncated = output.tell() > 1024 * 1024
    outcome = {0: "No detections reported", 1: "Detections reported; no files were removed"}.get(
        result.returncode, "Scan did not complete successfully")
    stamp = save(report, f"{outcome}.\nScope: {str(root)!r}, same filesystem only, current-user access and ClamAV limits apply.\n"
         f"Signatures are managed by your system. No files quarantined or deleted.\n\n{log}"
         + ("\n[Output truncated at 1 MiB.]" if truncated else ""))
    # ClamAV returns 1 for detections in a completed scan and 2 for an engine
    # error. Keep detections a successful command, but never signal an error as success.
    return outcome, result.returncode in (0, 1), stamp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("routine", choices=LABELS)
    parser.add_argument("--root", type=Path, help="Override the default folder to scan or inspect.")
    parser.add_argument("--receipt", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    report = STATE / f"{args.routine}.txt"

    def write_report(body):
        return save(report, f"{LABELS[args.routine]} | {datetime.now().astimezone().isoformat()}\n\n{body}\n")

    def report_line(stamp):
        return f"Report: {report}\n" + (f"TARDI_REPORT: {json.dumps(stamp)}\n" if args.receipt else "")

    try:
        candidate = args.root or (downloads() if args.routine == "clutter" else Path.home())
        root = candidate.expanduser().resolve(strict=True)
        if not root.is_dir():
            raise IncompleteRoutine("The selected root is not a folder.")
        if args.routine == "scan":
            message, completed, stamp = scan(root, report)
            print(message)
            print(report_line(stamp), end="")
            return 0 if completed else 1
        body = clutter(root) if args.routine == "clutter" else disk(root, STATE / "ssd-baseline.json")
        stamp = write_report(body)
        print(report_line(stamp), end="")
        return 0
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        # Keep a fresh, actionable report rather than leaving a prior run's
        # report looking current. A failed report write should still exit nonzero.
        message = str(exc).encode("utf-8", "backslashreplace").decode("utf-8")
        try:
            stamp = write_report(message)
        except OSError:
            parser.exit(1, f"{message}\nCould not save a new report.\n")
        parser.exit(1, f"{message.splitlines()[0] if message else 'Routine did not complete.'}\n" + report_line(stamp))


if __name__ == "__main__":
    raise SystemExit(main())
