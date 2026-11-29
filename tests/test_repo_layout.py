"""Smoke tests for the repo skeleton.

They guard two things that must never break silently:
1. the folder layout every later phase builds on, and
2. the .gitignore rules that keep secrets and data out of git.
"""

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_FOLDERS = [
    "simulator",
    "ingestion",
    "spark",
    "dbt",
    "airflow",
    "ai",
    "api",
    "ui",
    "infra",
    "privacy",
    "docs/adr",
]


def is_git_ignored(path: str) -> bool:
    """Ask git itself whether `path` would be ignored (tests the real behaviour, not the text)."""
    result = subprocess.run(
        ["git", "check-ignore", "--quiet", "--no-index", path],
        cwd=REPO_ROOT,
        check=False,
    )
    # 0 = ignored, 1 = not ignored, anything else = git error
    assert result.returncode in (0, 1), f"git check-ignore failed for {path}"
    return result.returncode == 0


@pytest.mark.parametrize("folder", EXPECTED_FOLDERS)
def test_expected_folder_exists(folder):
    assert (REPO_ROOT / folder).is_dir(), f"missing folder: {folder}/"


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".env.local",
        "data/loans.csv",
        "server.key",
        ".venv/bin/python",
        ".claude/settings.json",
        # personal planning notes stay local
        "CLAUDE.md",
        "PLAN.md",
        "PRIVACY_PLAN.md",
        "docs/linkedin/phase-0.md",
    ],
)
def test_secrets_and_data_are_ignored(path):
    assert is_git_ignored(path), f"{path} should be ignored by git"


def test_env_example_is_not_ignored():
    # .env.example documents which settings exist (no real values), so it must be committable.
    assert not is_git_ignored(".env.example")
