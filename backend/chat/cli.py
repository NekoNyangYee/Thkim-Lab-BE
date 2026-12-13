import argparse
from pymysql.err import IntegrityError

from .repositories.accounts import issue_account
from .repositories.database import init_db


def main():
    parser = argparse.ArgumentParser(description="Issue a Neko 1 account")
    parser.add_argument("username")
    parser.add_argument("--role", choices=("admin", "user"), default="user")
    args = parser.parse_args()
    init_db()
    try:
        print(issue_account(args.username, args.role))
    except (IntegrityError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
