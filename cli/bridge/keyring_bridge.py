from __future__ import annotations

import sys

import keyring


def main() -> int:
    if len(sys.argv) != 4 or sys.argv[1] not in {"get", "set", "delete"}:
        print("usage: keyring_bridge.py <get|set|delete> <service> <account>", file=sys.stderr)
        return 2
    action, service, account = sys.argv[1:]
    if action == "get":
        value = keyring.get_password(service, account)
        if value is not None:
            sys.stdout.write(value)
        return 0
    if action == "set":
        keyring.set_password(service, account, sys.stdin.read())
        return 0
    try:
        keyring.delete_password(service, account)
    except keyring.errors.PasswordDeleteError:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
