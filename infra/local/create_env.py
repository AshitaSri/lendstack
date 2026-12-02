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


def env_keys(text: str) -> list[str]:
    return [
        line.split("=", 1)[0]
        for line in text.splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    ]


def add_missing_settings(example: Path, target: Path) -> list[str]:
    """Append settings that are in `example` but not yet in `target` (e.g. a newly added
    service's password). Existing values are never changed. Returns the keys added."""
    existing = set(env_keys(target.read_text()))
    new_lines = [
        line
        for line in fill_secrets(example.read_text()).splitlines()
        if "=" in line and not line.startswith("#") and line.split("=", 1)[0] not in existing
    ]
    if new_lines:
        with target.open("a") as f:
            f.write("\n# --- added later by `make env` ---\n" + "\n".join(new_lines) + "\n")
    return [line.split("=", 1)[0] for line in new_lines]


def main() -> int:
    target = REPO_ROOT / ".env"
    if create_env(REPO_ROOT / ".env.example", target):
        print("Created .env with fresh random secrets (ignored by git).")
        return 0
    added = add_missing_settings(REPO_ROOT / ".env.example", target)
    if added:
        print("Added new settings to .env:", ", ".join(added))
    else:
        print(".env is up to date.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
