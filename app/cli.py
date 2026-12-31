import argparse
import getpass
import sys

from sqlalchemy import select

import app.models  # noqa: F401
from app.core.database import SessionLocal
from app.core.security import hash_password
from app.models.user import User, UserRole


def create_admin(email: str, full_name: str, reset_password: bool = False) -> int:
    normalized = email.strip().lower()
    if not normalized or "@" not in normalized:
        print("Error: valid email address is required.", file=sys.stderr)
        return 1

    with SessionLocal() as db:
        existing = db.scalar(select(User).where(User.email == normalized))
        if existing is not None:
            existing.role = UserRole.ADMIN
            existing.is_active = True
            existing.failed_login_attempts = 0
            existing.locked_until = None
            if reset_password:
                password = getpass.getpass("New admin password (min 8 chars): ")
                confirm = getpass.getpass("Confirm password: ")
                if len(password) < 8 or password != confirm:
                    print("Error: passwords must match and be at least 8 chars.", file=sys.stderr)
                    return 1
                existing.hashed_password = hash_password(password)
                existing.token_version += 1
            db.commit()
            print(f"Promoted existing user '{normalized}' (id={existing.id}) to admin.")
            return 0

        password = getpass.getpass("Admin password (min 8 chars): ")
        confirm = getpass.getpass("Confirm password: ")
        if len(password) < 8 or password != confirm:
            print("Error: passwords must match and be at least 8 chars.", file=sys.stderr)
            return 1

        admin = User(
            email=normalized,
            full_name=full_name.strip() or "Admin",
            hashed_password=hash_password(password),
            role=UserRole.ADMIN,
            is_active=True,
        )
        db.add(admin)
        db.commit()
        db.refresh(admin)
        print(f"Created admin user '{normalized}' (id={admin.id}).")
        return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Booking Management API CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    admin_cmd = sub.add_parser("create-admin", help="Create or promote an admin user")
    admin_cmd.add_argument("--email", required=True)
    admin_cmd.add_argument("--name", default="Admin")
    admin_cmd.add_argument("--reset-password", action="store_true")

    args = parser.parse_args()
    if args.command == "create-admin":
        raise SystemExit(create_admin(args.email, args.name, args.reset_password))


if __name__ == "__main__":
    main()