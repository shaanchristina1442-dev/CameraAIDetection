"""
Delete events and their frames once they pass the retention window.

Task T. A written retention policy that nothing enforces is an intention. It
also limits what a breach can expose: footage of identifiable people that no
longer exists cannot leak.

Events a reviewer CONFIRMED are kept by default - someone acted on those, and
the record of why should outlive the routine footage around it. Everything
else goes, with the deletion itself written to the audit log.

Usage:
    python scripts/purge_expired.py --dry-run      # always do this first
    python scripts/purge_expired.py
    python scripts/purge_expired.py --days 7
    python scripts/purge_expired.py --include-confirmed

Run it from cron or launchd; the runbook in docs/ has an example.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import config        # noqa: E402
from storage import repository     # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="Apply the retention policy.")
    ap.add_argument("--days", type=float, default=config.RETENTION_DAYS,
                    help=f"keep events newer than this (default {config.RETENTION_DAYS})")
    ap.add_argument("--include-confirmed", action="store_true",
                    help="also delete events a reviewer confirmed")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    repository.init()
    candidates = repository.events_older_than(
        args.days, keep_confirmed=not args.include_confirmed)
    if not candidates:
        print(f"Nothing older than {args.days} days. Nothing to do.")
        return

    ids = [c["event_id"] for c in candidates]
    frames = repository.frame_paths_for(ids)
    kept_note = "" if args.include_confirmed else " (confirmed events kept)"

    print(f"{len(ids)} event(s) and {len(frames)} frame file(s) older than "
          f"{args.days} days{kept_note}")
    print(f"  oldest: {candidates[0]['created_at']}")
    print(f"  newest: {candidates[-1]['created_at']}")

    if args.dry_run:
        print("\nDry run - nothing deleted.")
        return

    removed_files = 0
    for rel in frames:
        path = os.path.join(config.EVENTS_DIR, rel)
        try:
            os.remove(path)
            removed_files += 1
        except FileNotFoundError:
            pass   # already gone; the row still needs removing

    for event_id in ids:
        repository.delete_event(event_id)

    repository.audit("purge", detail=(f"{len(ids)} events, {removed_files} frame files, "
                                      f"older than {args.days} days"))
    print(f"\nDeleted {len(ids)} event(s) and {removed_files} frame file(s).")
    print("Recorded in the audit log.")


if __name__ == "__main__":
    main()
