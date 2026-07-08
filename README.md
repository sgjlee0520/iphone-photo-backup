# iphone-photo-backup

Back up an iPhone's camera roll to a local folder (or external drive) **directly over
the USB cable**, organized into date folders. No iCloud, no full-device backup, no
kernel extensions.

It reads the phone's `/DCIM` camera roll through the AFC (Apple File Conduit) service
and copies full-resolution originals (HEIC/JPEG/PNG/MOV/…) into `YYYY/YYYY-MM/`
folders based on each file's capture date. It can optionally delete the files from the
phone afterward — but only ones whose local copy has been verified.

## Why not just use iCloud / Image Capture?

- **iCloud** only has what was actually uploaded. If your iCloud storage filled up,
  most of your photos may live **only on the phone** and never reach iCloud — this tool
  gets those.
- **Image Capture** works but is manual and clumsy for large libraries. This is a
  scriptable, resumable alternative.

## Requirements

- macOS or Linux
- Python 3.9+
- [`pymobiledevice3`](https://github.com/doronz88/pymobiledevice3)

```bash
pip install -r requirements.txt
# or: pipx install pymobiledevice3
```

Plug in the iPhone, unlock it, and tap **Trust This Computer** the first time.

## Usage

```bash
# Back up the camera roll (safe to re-run — it resumes):
python iphone_photo_backup.py /Volumes/MyDrive/iphone-backup

# Re-check an existing backup against the phone, copy nothing:
python iphone_photo_backup.py /Volumes/MyDrive/iphone-backup --verify-only

# Back up, verify, then delete the verified files from the phone:
python iphone_photo_backup.py /Volumes/MyDrive/iphone-backup --delete

# Preview a delete without touching anything:
python iphone_photo_backup.py /Volumes/MyDrive/iphone-backup --delete --dry-run
```

### Options

| Flag            | Description                                                        |
|-----------------|-------------------------------------------------------------------|
| `--source PATH` | Device folder to copy (default `/DCIM`)                           |
| `--udid UDID`   | Target a specific device when more than one is attached           |
| `--verify-only` | Skip copying; only verify an existing backup                      |
| `--delete`      | After a **fully verified** backup, delete those files from phone  |
| `--yes`         | Skip the interactive `DELETE` confirmation (use with `--delete`)  |
| `--dry-run`     | Show what would be copied/deleted without changing anything       |

## How it's kept safe

- **Resumable.** Files already present at the correct size are skipped, so you can
  stop and re-run freely. Copies are written to a `.part` temp file and atomically
  renamed, so an interrupted copy is never mistaken for a complete one.
- **Verify before delete.** `--delete` removes a file **only** if a local copy exists
  and its size matches the device. If verification finds any mismatch or missing file,
  deletion is refused entirely.
- **Deterministic layout.** The device→local mapping is fixed, so copy, verify, and
  delete always agree on the same paths.

## ⚠️ Read this before using `--delete`

- **AFC deletion is low-level.** It removes the underlying file. The Photos app may
  briefly show broken thumbnails until it reconciles. The **cleanest** way to delete is
  still selecting and deleting in the Photos app; this flag is a convenience.
- **iCloud:** if a photo is also synced to iCloud, deleting it here can cause sync
  inconsistency (and iCloud deletions propagate to your other devices). Only use
  `--delete` on a phone whose photos are **not** fully synced to iCloud.
- Size-match verification confirms a file was copied completely; it is not a
  content hash. For an irreplaceable archive, keep a second copy.

## License

MIT — see [LICENSE](LICENSE).
