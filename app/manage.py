"""Small maintenance commands, run where the app runs:

    docker compose exec certiguard python -m app.manage lock-demo     # demo data becomes read-only
    docker compose exec certiguard python -m app.manage unlock-demo
    docker compose exec certiguard python -m app.manage status

"Read-only" applies to everyone except the admin: visitors of the public site can
look at the demo events and batch, and try editing and deleting on their own ones,
but cannot remove the demo for the next person.
"""
from __future__ import annotations

import sys

from . import db


def main(argv: list[str]) -> int:
    db.init()
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd in ("lock-demo", "unlock-demo"):
        from . import services
        if cmd == "lock-demo":
            n = services.lock_demo_data()
            print(f"Demo data locked (read-only for non-admins): {n['events']} event(s), "
                  f"{n['batches']} batch(es), {n['results']} result(s) newly locked.")
        else:
            services.unlock_demo_data()
            print("Demo data unlocked.")
        return 0
    if cmd == "status":
        for table in ("events", "batches", "results"):
            row = db.one(f"SELECT COUNT(*) AS n, SUM(locked) AS locked FROM {table}")
            print(f"{table:8s} {row['n'] or 0:4d}  ({row['locked'] or 0} read-only)")
        users = db.one("SELECT COUNT(*) AS n FROM users")["n"]
        print(f"users    {users:4d}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
