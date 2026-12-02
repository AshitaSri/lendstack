"""Tests for infra/local/create_env.py, the script that writes .env with random secrets."""

import base64
import stat

from infra.local.create_env import (
    GENERATE,
    GENERATE_FERNET,
    REPO_ROOT,
    add_missing_settings,
    create_env,
    fill_secrets,
)

TEMPLATE = """# a comment with = in it stays as is
USERNAME=lendstack
PASSWORD=__GENERATE__
OTHER_PASSWORD=__GENERATE__
FERNET_KEY=__GENERATE_FERNET__
"""

SECRET_WORDS = ("PASSWORD", "SECRET", "FERNET")


def parse_env(text: str) -> dict[str, str]:
    pairs = (line.split("=", 1) for line in text.splitlines() if line and not line.startswith("#"))
    return {key: value for key, value in pairs}


def test_all_placeholders_are_replaced():
    filled = fill_secrets(TEMPLATE)
    assert GENERATE not in filled
    assert GENERATE_FERNET not in filled


def test_other_lines_are_left_unchanged():
    filled = fill_secrets(TEMPLATE)
    assert "# a comment with = in it stays as is" in filled.splitlines()
    assert parse_env(filled)["USERNAME"] == "lendstack"


def test_each_secret_is_unique_and_long():
    values = parse_env(fill_secrets(TEMPLATE))
    assert values["PASSWORD"] != values["OTHER_PASSWORD"]
    assert len(values["PASSWORD"]) >= 32


def test_fernet_key_has_the_format_airflow_expects():
    key = parse_env(fill_secrets(TEMPLATE))["FERNET_KEY"]
    assert len(base64.urlsafe_b64decode(key)) == 32


def test_create_env_writes_a_file_only_you_can_read(tmp_path):
    example = tmp_path / ".env.example"
    example.write_text(TEMPLATE)
    target = tmp_path / ".env"

    assert create_env(example, target) is True
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_create_env_never_overwrites_an_existing_env(tmp_path):
    example = tmp_path / ".env.example"
    example.write_text(TEMPLATE)
    target = tmp_path / ".env"
    target.write_text("PASSWORD=the-one-postgres-already-uses\n")

    assert create_env(example, target) is False
    assert target.read_text() == "PASSWORD=the-one-postgres-already-uses\n"


def test_committed_env_example_holds_no_real_secrets():
    values = parse_env((REPO_ROOT / ".env.example").read_text())
    secret_keys = [key for key in values if any(word in key for word in SECRET_WORDS)]

    assert secret_keys, "expected some secret settings in .env.example"
    for key in secret_keys:
        assert values[key] in (GENERATE, GENERATE_FERNET), f"{key} must be a placeholder"


def test_new_settings_are_added_without_touching_existing_ones(tmp_path):
    example = tmp_path / ".env.example"
    target = tmp_path / ".env"
    target.write_text("PASSWORD=the-one-postgres-already-uses\n")
    example.write_text("PASSWORD=__GENERATE__\nNEW_SERVICE_PASSWORD=__GENERATE__\n")

    assert add_missing_settings(example, target) == ["NEW_SERVICE_PASSWORD"]
    values = parse_env(target.read_text())
    assert values["PASSWORD"] == "the-one-postgres-already-uses"
    assert len(values["NEW_SERVICE_PASSWORD"]) >= 32
    assert add_missing_settings(example, target) == []  # running again adds nothing
