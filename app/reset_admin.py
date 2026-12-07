"""Reset an existing local administrator from a trusted terminal."""

import argparse
import sys
from secrets import token_urlsafe

from argon2.exceptions import HashingError
from sqlalchemy.exc import SQLAlchemyError

from app.config import ConfigError, load_settings
from app.core.admin import recover_admin
from app.core.auth import hash_password, username_key
from app.database import create_database_engine


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    args = parser.parse_args(argv)
    key = username_key(args.username)
    if key is None:
        print("No eligible administrator found.", file=sys.stderr)
        return 1

    try:
        settings = load_settings()
        engine = create_database_engine(settings.data_dir)
        try:
            temporary = token_urlsafe(32)
            changed = recover_admin(engine, key, hash_password(temporary))
        finally:
            engine.dispose()
    except (ConfigError, OSError, SQLAlchemyError, HashingError):
        print(
            "Could not reset the administrator. Check configuration and database access.",
            file=sys.stderr,
        )
        return 2

    if not changed:
        print("No eligible administrator found.", file=sys.stderr)
        return 1
    print(temporary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
