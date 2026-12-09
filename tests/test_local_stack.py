"""Guards for compose.yaml: the local stack must stay small, private and free of secrets."""

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_TEXT = (REPO_ROOT / "compose.yaml").read_text()
SERVICES = yaml.safe_load(COMPOSE_TEXT)["services"]

# Docker's VM has ~3.8 GB on this laptop; keep ~0.3 GB for the VM itself.
MEMORY_BUDGET_BYTES = int(3.5 * 1024**3)
SECRET_WORDS = ("PASSWORD", "SECRET", "FERNET", "SQL_ALCHEMY_CONN")


def to_bytes(size: str) -> int:
    """'512m' -> 536870912, '2g' -> 2147483648."""
    units = {"k": 1024, "m": 1024**2, "g": 1024**3}
    return int(size[:-1]) * units[size[-1].lower()]


def test_core_services_are_defined():
    assert {"postgres", "rustfs", "airflow", "mongo", "trino"} <= set(SERVICES)


@pytest.mark.parametrize("name", SERVICES)
def test_every_service_has_a_memory_cap(name):
    assert "mem_limit" in SERVICES[name], f"{name} needs mem_limit"


def test_total_memory_fits_the_laptop_budget():
    total = sum(to_bytes(service["mem_limit"]) for service in SERVICES.values())
    assert total <= MEMORY_BUDGET_BYTES, f"stack caps add up to {total / 1024**3:.1f} GB"


@pytest.mark.parametrize("name", SERVICES)
def test_every_service_has_a_healthcheck(name):
    assert "healthcheck" in SERVICES[name], f"{name} needs a healthcheck for `make up` to wait on"


@pytest.mark.parametrize("name", SERVICES)
def test_image_version_is_pinned(name):
    _, sep, tag = SERVICES[name]["image"].rpartition(":")
    assert sep and tag != "latest", f"{name} must pin an image version, not :latest"


@pytest.mark.parametrize("name", SERVICES)
def test_ports_are_only_reachable_from_this_laptop(name):
    for port in SERVICES[name].get("ports", []):
        assert str(port).startswith("127.0.0.1:"), f"{name} exposes {port} beyond localhost"


def test_no_hardcoded_secrets():
    for name, service in SERVICES.items():
        for key, value in service.get("environment", {}).items():
            if any(word in key for word in SECRET_WORDS):
                assert "${" in str(value), f"{name}.{key} must come from .env, not be written here"


def test_every_variable_used_is_documented_in_env_example():
    used = set(re.findall(r"\$\{(\w+)\}", COMPOSE_TEXT))
    example = (REPO_ROOT / ".env.example").read_text().splitlines()
    documented = {line.split("=", 1)[0] for line in example if "=" in line and line[0] != "#"}
    assert used <= documented, f"missing from .env.example: {sorted(used - documented)}"
