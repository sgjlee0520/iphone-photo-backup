#!/usr/bin/env python3
"""Back up an iPhone camera roll to a local folder over USB, organized by date.

Reads the phone's /DCIM camera roll directly over the USB cable using the AFC
(Apple File Conduit) service — no iCloud, no full-device backup, no kernel
extensions. Files are copied into YYYY/YYYY-MM/ folders based on their capture
date and can optionally be deleted from the phone afterward, but only once the
local copy has been verified.

Examples:
    # Back up the camera roll (resumable — safe to re-run):
    python iphone_photo_backup.py /Volumes/MyDrive/iphone-backup

    # Just re-check an existing backup against the phone:
    python iphone_photo_backup.py /Volumes/MyDrive/iphone-backup --verify-only

    # Back up, verify, then delete the verified files from the phone:
    python iphone_photo_backup.py /Volumes/MyDrive/iphone-backup --delete

    # Preview what a delete would remove, without touching anything:
    python iphone_photo_backup.py /Volumes/MyDrive/iphone-backup --delete --dry-run
"""

import argparse
import asyncio
import os
import sys
from datetime import datetime

try:
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.afc import AfcService
except ImportError:
    sys.exit(
        "pymobiledevice3 is not installed.\n"
        "Install it with:  pip install pymobiledevice3\n"
        "(or:  pipx install pymobiledevice3)"
    )

DEFAULT_SOURCE = "/DCIM"
CHUNK = 4 * 1024 * 1024  # 4 MiB read blocks — memory-safe for large videos

# pymobiledevice3 v9+ exposes an async API: connection and all AFC I/O calls
# are coroutines and must be awaited. This script is async throughout.


# --------------------------------------------------------------------------- #
# Device connection
# --------------------------------------------------------------------------- #
async def connect(udid=None):
    """Connect to a USB-attached iPhone and return an AFC service handle."""
    try:
        lockdown = await create_using_usbmux(serial=udid)
    except Exception as exc:  # noqa: BLE001 - surface a friendly message for any failure
        sys.exit(
            f"Could not connect to an iPhone over USB: {exc}\n"
            "Checks: is the phone plugged in, unlocked, and did you tap "
            '"Trust This Computer"?'
        )
    info = getattr(lockdown, "all_values", {}) or {}
    print(
        f"Connected to {info.get('DeviceName', 'iPhone')} "
        f"(iOS {info.get('ProductVersion', '?')})"
    )
    return AfcService(lockdown)


# --------------------------------------------------------------------------- #
# Enumerating the camera roll
# --------------------------------------------------------------------------- #
def _to_datetime(value):
    """Coerce an AFC timestamp (datetime, seconds, or nanoseconds) to datetime."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)) and value > 0:
        seconds = value / 1e9 if value > 1e12 else value  # ns vs s heuristic
        try:
            return datetime.fromtimestamp(seconds)
        except (OverflowError, OSError, ValueError):
            return None
    return None


async def iter_files(afc, root):
    """Yield (device_path, size_bytes, capture_date) for every file under root."""
    for name in await afc.listdir(root):
        if name in (".", ".."):
            continue
        path = f"{root}/{name}"
        try:
            info = await afc.stat(path)
        except Exception:  # noqa: BLE001 - skip anything we can't stat
            continue
        if info.get("st_ifmt") == "S_IFDIR":
            async for item in iter_files(afc, path):
                yield item
        elif info.get("st_ifmt") == "S_IFREG":
            if name.startswith("."):  # skip hidden/system files (.MISC etc.)
                continue
            size = int(info.get("st_size", 0))
            date = _to_datetime(info.get("st_birthtime")) or _to_datetime(
                info.get("st_mtime")
            )
            yield path, size, date


# --------------------------------------------------------------------------- #
# Planning: map each device file to a deterministic local destination
# --------------------------------------------------------------------------- #
async def build_plan(afc, source, dest_root):
    """Return a list of (device_path, size, date, local_path).

    Destinations are YYYY/YYYY-MM/<filename>. The mapping is deterministic
    (sorted by device path) so re-running produces identical paths, which is
    what makes copy/verify/delete agree and makes resuming safe. Name
    collisions across folders get a numeric suffix instead of overwriting.
    """
    files = [item async for item in iter_files(afc, source)]
    files.sort(key=lambda item: item[0])

    plan = []
    occurrences = {}
    for device_path, size, date in files:
        name = os.path.basename(device_path)
        subdir = (
            os.path.join(date.strftime("%Y"), date.strftime("%Y-%m"))
            if date
            else "undated"
        )
        base_dst = os.path.join(dest_root, subdir, name)
        seen = occurrences.get(base_dst, 0)
        occurrences[base_dst] = seen + 1
        if seen == 0:
            local_path = base_dst
        else:
            stem, ext = os.path.splitext(base_dst)
            local_path = f"{stem}_{seen}{ext}"
        plan.append((device_path, size, date, local_path))
    return plan


# --------------------------------------------------------------------------- #
# Copy / verify / delete
# --------------------------------------------------------------------------- #
def _human(num_bytes):
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f}{unit}"
        value /= 1024


def already_copied(local_path, size):
    """True if a finished local copy of the expected size already exists."""
    return os.path.exists(local_path) and os.path.getsize(local_path) == size


async def copy_file(afc, device_path, local_path):
    """Copy one file from the device, writing to a .part temp then renaming."""
    os.makedirs(os.path.dirname(local_path), exist_ok=True)
    tmp = local_path + ".part"
    handle = await afc.fopen(device_path, "r")
    try:
        with open(tmp, "wb") as out:
            while True:
                chunk = await afc.fread(handle, CHUNK)
                if not chunk:
                    break
                out.write(chunk)
    finally:
        await afc.fclose(handle)
    os.replace(tmp, local_path)  # atomic: a complete file is never half-written


async def run_copy(afc, plan, dry_run=False):
    """Copy every planned file, skipping ones already present at the right size."""
    total = len(plan)
    total_bytes = sum(size for _, size, _, _ in plan)
    print(f"\nCamera roll: {total} files, {_human(total_bytes)} total")

    copied = skipped = 0
    done_bytes = 0
    for index, (device_path, size, _date, local_path) in enumerate(plan, 1):
        done_bytes += size
        if already_copied(local_path, size):
            skipped += 1
            continue
        if dry_run:
            print(f"  would copy  {device_path} -> {local_path}")
            copied += 1
            continue
        try:
            await copy_file(afc, device_path, local_path)
            copied += 1
        except Exception as exc:  # noqa: BLE001 - report and keep going
            print(f"  ERROR copying {device_path}: {exc}", file=sys.stderr)
            continue
        if copied % 25 == 0 or index == total:
            pct = 100 * done_bytes / total_bytes if total_bytes else 100
            print(
                f"  {index}/{total} files  ({_human(done_bytes)}, {pct:.0f}%)  "
                f"copied={copied} skipped={skipped}"
            )
    print(f"\nCopy complete: {copied} copied, {skipped} already present.")


def run_verify(plan):
    """Compare each planned local file against the device size. Return the report."""
    ok, mismatch, missing = [], [], []
    for device_path, size, _date, local_path in plan:
        if not os.path.exists(local_path):
            missing.append((device_path, local_path))
        elif os.path.getsize(local_path) == size:
            ok.append((device_path, local_path))
        else:
            mismatch.append((device_path, local_path))

    print("\n=== Verification ===")
    print(f"  OK:       {len(ok)}")
    print(f"  MISSING:  {len(missing)}")
    print(f"  MISMATCH: {len(mismatch)}")
    for device_path, local_path in (missing + mismatch)[:20]:
        print(f"    ! {device_path} -> {local_path}")
    if len(missing) + len(mismatch) > 20:
        print(f"    ... and {len(missing) + len(mismatch) - 20} more")
    return ok, mismatch, missing


async def run_delete(afc, plan, verified_ok, assume_yes=False, dry_run=False):
    """Delete files from the phone — ONLY those that passed verification."""
    verified_paths = {device_path for device_path, _ in verified_ok}
    eligible = [item for item in plan if item[0] in verified_paths]

    if not eligible:
        print("\nNothing is eligible for deletion (no verified files).")
        return

    print(f"\n{len(eligible)} verified files are eligible to delete from the phone.")
    print(
        "WARNING: This removes the files from the device over AFC. If any of these\n"
        "photos are also in iCloud, deletion can cause sync inconsistency. The\n"
        "cleanest deletion is still doing it manually in the Photos app."
    )
    if dry_run:
        for device_path, _size, _date, _local in eligible[:20]:
            print(f"  would delete {device_path}")
        if len(eligible) > 20:
            print(f"  ... and {len(eligible) - 20} more")
        print("\n(dry run — nothing deleted)")
        return

    if not assume_yes:
        answer = input("Type DELETE to permanently remove these from the phone: ")
        if answer.strip() != "DELETE":
            print("Aborted — nothing deleted.")
            return

    deleted = 0
    for device_path, _size, _date, local_path in eligible:
        # Final guard: re-confirm the local copy is intact right before deleting.
        if not os.path.exists(local_path):
            print(f"  SKIP (local copy gone) {device_path}", file=sys.stderr)
            continue
        try:
            await afc.rm(device_path)
            deleted += 1
        except Exception as exc:  # noqa: BLE001
            print(f"  ERROR deleting {device_path}: {exc}", file=sys.stderr)
    print(f"\nDeleted {deleted} files from the phone.")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
async def run(args):
    afc = await connect(args.udid)
    async with afc:
        plan = await build_plan(afc, args.source, os.path.abspath(args.dest))
        if not plan:
            print(f"No files found under {args.source} on the device.")
            return 1

        if not args.verify_only:
            await run_copy(afc, plan, dry_run=args.dry_run)

        ok, mismatch, missing = run_verify(plan)

        if args.delete:
            if args.dry_run:
                await run_delete(afc, plan, ok, dry_run=True)
            elif mismatch or missing:
                print(
                    "\nRefusing to delete: the backup did not fully verify "
                    f"({len(mismatch)} mismatched, {len(missing)} missing). "
                    "Re-run the backup until verification is clean."
                )
            else:
                await run_delete(afc, plan, ok, assume_yes=args.yes)

    # Exit non-zero if verification found problems, so scripts/CI can react.
    return 1 if (mismatch or missing) else 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Back up an iPhone camera roll over USB, organized by date."
    )
    parser.add_argument("dest", help="Destination folder for the backup")
    parser.add_argument(
        "--source", default=DEFAULT_SOURCE,
        help=f"Device folder to copy (default: {DEFAULT_SOURCE})",
    )
    parser.add_argument("--udid", help="Target a specific device by UDID")
    parser.add_argument(
        "--verify-only", action="store_true",
        help="Skip copying; just verify an existing backup against the phone",
    )
    parser.add_argument(
        "--delete", action="store_true",
        help="After a verified backup, delete the verified files from the phone",
    )
    parser.add_argument(
        "--yes", action="store_true",
        help="Skip the interactive DELETE confirmation (use with --delete)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Show what would be copied/deleted without changing anything",
    )
    args = parser.parse_args(argv)
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
