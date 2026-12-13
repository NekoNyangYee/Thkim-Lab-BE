import re
import sys

from .repositories.accounts import USERNAME_PATTERN, provision_accounts
from .repositories.database import init_db


def main():
    entries = []
    usernames = set()
    for number, line in enumerate(sys.stdin, 1):
        values = line.split()
        if not values:
            continue
        if len(values) != 3:
            raise SystemExit(f"Invalid account record on line {number}.")
        role, username, password = values
        if (role not in {"admin", "user"} or not re.fullmatch(USERNAME_PATTERN, username)
                or username in usernames or len(password) > 128):
            raise SystemExit(f"Invalid account record on line {number}.")
        entries.append((role, username, password))
        usernames.add(username)
    if not entries:
        raise SystemExit("Supply account records on standard input.")
    init_db()
    provision_accounts(entries)
    for role, username, _ in entries:
        print(f"{role} {username}")


if __name__ == "__main__":
    main()
