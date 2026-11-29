"""Create a local .env from .env.example, filling every placeholder with a random secret.

Run it with `make env` (`make up` also runs it when .env is missing).
It never overwrites an existing .env: Postgres stores its password when its data volume is
first created, so changing passwords later would lock you out of your own local database.
"""

import base64
import secrets
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

GENERATE = "__GENERATE__"  # -> random URL-safe password
GENERATE_FERNET = "__GENERATE_FERNET__"  # -> Fernet key (Airflow's encryption key format)


def new_fernet_key() -> str:
    """32 random bytes, URL-safe base64: exactly what cryptography.Fernet.generate_key() makes."""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def fill_secrets(template: str) -> str:
    """Replace placeholder values in `KEY=value` lines; leave every other line unchanged."""
    out = []
    for line in template.splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.lstrip().startswith("#"):
            if value == GENERATE_FERNET:
                line = f"{key}={new_fernet_key()}"
            elif value == GENERATE:
                line = f"{key}={secrets.token_urlsafe(24)}"
        out.append(line)
    return "\n".join(out) + "\n"


def create_env(example: Path, target: Path) -> bool:
    """Write `target` from `example`. Returns False and changes nothing if `target` exists."""
    if target.exists():
        return False
    target.write_text(fill_secrets(example.read_text()))
    target.chmod(0o600)  # readable by your user only
    return True


def main() -> int:
    created = create_env(REPO_ROOT / ".env.example", REPO_ROOT / ".env")
    if created:
        print("Created .env with fresh random secrets (ignored by git).")
    else:
        print(".env already exists, left unchanged.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
