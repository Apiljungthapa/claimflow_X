"""
Create a user from the command line (there is no public sign-up).

    python -m scripts.create_user --email admin@company.com --username admin \
        --name "System Admin" --role SUPER_ADMIN
(password is prompted securely)
"""
import argparse
import asyncio
import getpass
import sys

from pydantic import ValidationError

from app.modules.auth.models import Role
from app.modules.auth.schemas import UserCreate
from app.modules.auth.service import AuthService
from app.shared.cache import redis_client
from app.shared.database import SessionLocal, engine
from app.shared.exceptions import AppError


async def main() -> int:
    parser = argparse.ArgumentParser(description="Create a ClaimFlow user")
    parser.add_argument("--email", required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--role", default="EMPLOYEE", choices=[r.value for r in Role])
    args = parser.parse_args()

    password = getpass.getpass("Password: ")
    if password != getpass.getpass("Confirm password: "):
        print("Passwords do not match", file=sys.stderr)
        return 1

    try:
        data = UserCreate(
            email=args.email, username=args.username, full_name=args.name, password=password, role=Role(args.role)
        )
        async with SessionLocal() as db:
            user = await AuthService(db, redis_client).create_user(data)
        print(f"Created user {user.username} ({user.email}) role={user.role.value} id={user.id}")
        return 0
    except ValidationError as e:
        print(e, file=sys.stderr)
        return 1
    except AppError as e:
        print(e.message, file=sys.stderr)
        return 1
    finally:
        await redis_client.aclose()
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
