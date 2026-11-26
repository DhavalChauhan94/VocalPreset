"""Admin tasks from the server's shell (never exposed over HTTP).

  python -m server.cli create-admin you@example.com      # asks for the password twice (not echoed)
  python -m server.cli make-admin  existing@example.com
  python -m server.cli purge                              # delete expired takes + files now
"""
import getpass
import sys

from sqlalchemy import func, select

from .db import session_scope
from .deps import now
from .models import User
from .security import hash_password, password_problem


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "purge":
        from . import pipeline
        pipeline.purge_expired()
        return 0
    if len(argv) != 3:
        print(__doc__)
        return 2
    email = argv[2].strip().lower()
    with session_scope() as db:
        u = db.execute(select(User).where(func.lower(User.email) == email)).scalar_one_or_none()
        if cmd == "make-admin":
            if u is None:
                print("no such user")
                return 1
            u.role = "admin"
            print(f"{email} is now an admin")
            return 0
        if cmd == "create-admin":
            if u is not None:
                print("user exists; use make-admin")
                return 1
            pw = getpass.getpass("Password: ")
            if pw != getpass.getpass("Again: "):
                print("passwords differ")
                return 1
            if (p := password_problem(pw, email)):
                print(p)
                return 1
            db.add(User(email=email, password_hash=hash_password(pw), role="admin", email_verified_at=now()))
            print(f"admin {email} created")
            return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
