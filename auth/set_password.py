"""Set a password, or create an account: python -m auth.set_password person1"""

import getpass
import sys

from auth.auth_service import UserStoreError, set_password


def main():
    if len(sys.argv) != 2:
        sys.exit("Usage: python -m auth.set_password <user name or email>")
    password = getpass.getpass("New password: ")
    if password != getpass.getpass("Repeat password: "):
        sys.exit("The passwords differ.")
    try:
        saved, message = set_password(sys.argv[1], password)
    except UserStoreError as exc:
        sys.exit(str(exc))
    if not saved:
        sys.exit(message)
    print("Password saved.")


if __name__ == "__main__":
    main()
