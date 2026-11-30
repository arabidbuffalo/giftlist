"""Account maintenance from the server's shell, e.g. when someone forgets their password.

    docker exec -it giftlist python -m app.manage list
    docker exec -it giftlist python -m app.manage reset-password <username>
    docker exec -it giftlist python -m app.manage make-admin <username>
    docker exec -it giftlist python -m app.manage delete-user <username>
"""
from __future__ import annotations

import getpass
import sys

from . import accounts, db


def main(argv: list[str]) -> int:
    db.init()
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, args = argv[0], argv[1:]
    if cmd == "list":
        for u in db.list_users():
            full = db.user_by_name(u["username"])
            print(f"{u['username']:<20} {u['display_name']:<25} {u['items']:>3} items{'  (admin)' if full['is_admin'] else ''}")
        return 0
    if not args:
        print(f"Usage: python -m app.manage {cmd} <username>")
        return 1
    user = db.user_by_name(args[0])
    if not user:
        print(f"No account named {args[0]!r}.")
        return 1
    if cmd == "reset-password":
        pw = args[1] if len(args) > 1 else getpass.getpass("New password: ")
        if len(pw) < accounts.MIN_PASSWORD:
            print(f"Use at least {accounts.MIN_PASSWORD} characters.")
            return 1
        db.update_user(user["id"], {"password_hash": accounts.hash_password(pw)})
        db.delete_user_sessions(user["id"])
        print(f"Password changed for {user['username']}. They've been signed out everywhere.")
        return 0
    if cmd == "make-admin":
        db.update_user(user["id"], {"is_admin": 1})
        print(f"{user['username']} is now an admin.")
        return 0
    if cmd == "delete-user":
        if input(f"Delete {user['username']} and their whole list? Type the username to confirm: ").strip() != user["username"]:
            print("Cancelled.")
            return 1
        db.delete_user(user["id"])
        print("Deleted.")
        return 0
    print(f"Unknown command {cmd!r}.\n{__doc__}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
