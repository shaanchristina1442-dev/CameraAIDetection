"""
Create or update a dashboard account.

There is no sign-up page, by design: a surveillance tool anyone can register
for is not access control. Accounts are made here, by someone with shell
access to the machine.

Usage:
    python scripts/create_user.py you@example.com --role owner
    python scripts/create_user.py mate@example.com --name "Shaan"
    python scripts/create_user.py you@example.com --reset-password
    python scripts/create_user.py --list
    python scripts/create_user.py mate@example.com --disable

The password is typed at a prompt and never passed as an argument - an
argument would sit in your shell history and in the process list.
"""
import argparse
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from storage import repository  # noqa: E402


def ask_password() -> str:
    while True:
        first = getpass.getpass("Password (12+ characters): ")
        if len(first) < 12:
            print("  too short - 12 characters minimum. A passphrase is easier "
                  "to remember and harder to guess than punctuation.")
            continue
        if first != getpass.getpass("Repeat: "):
            print("  those did not match.")
            continue
        return first


def main():
    ap = argparse.ArgumentParser(description="Manage dashboard accounts.")
    ap.add_argument("email", nargs="?", help="account email address")
    ap.add_argument("--name", help="display name")
    ap.add_argument("--role", choices=repository.ROLES, default="reviewer",
                    help="owner may read the audit log and manage users")
    ap.add_argument("--reset-password", action="store_true")
    ap.add_argument("--disable", action="store_true", help="block sign-in")
    ap.add_argument("--enable", action="store_true", help="allow sign-in again")
    ap.add_argument("--list", action="store_true", help="list accounts")
    args = ap.parse_args()

    repository.init()

    if args.list:
        users = repository.list_users()
        if not users:
            print("No accounts yet.")
            return
        print(f"{'email':34} {'role':9} {'active':7} last sign-in")
        for u in users:
            print(f"{u['email']:34} {u['role']:9} "
                  f"{'yes' if u['active'] else 'no':7} {u['last_login_at'] or '-'}")
        return

    if not args.email:
        ap.error("an email address is required (or --list)")

    existing = repository.get_user_by_email(args.email)

    if args.disable or args.enable:
        if not existing:
            sys.exit(f"No account for {args.email}")
        repository.set_active(existing["id"], args.enable)
        repository.audit("user_enabled" if args.enable else "user_disabled",
                         subject=existing["id"], detail=args.email)
        print(f"{args.email} {'enabled' if args.enable else 'disabled'}")
        return

    if existing:
        if not args.reset_password:
            sys.exit(f"{args.email} already exists. Use --reset-password to change it.")
        repository.set_password(existing["id"], ask_password())
        repository.audit("password_reset", subject=existing["id"], detail=args.email)
        print(f"Password updated for {args.email}")
        return

    first = repository.count_users() == 0
    role = "owner" if first else args.role
    if first and args.role != "owner":
        print("First account - making it an owner so there is someone who can "
              "read the audit log.")
    user_id = repository.create_user(args.email, ask_password(), args.name, role)
    repository.audit("user_created", subject=user_id, detail=f"{args.email} ({role})")
    print(f"Created {args.email} as {role}.")
    print("Sign in at http://127.0.0.1:5000 after starting: python -m dashboard.app")


if __name__ == "__main__":
    main()
