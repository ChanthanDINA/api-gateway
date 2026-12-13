import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from render_kong_config import render  # noqa: E402

TEMPLATE = (ROOT / "kong/kong.yml.template").read_text("utf-8")
ENV = {
    "PARTNER_API_KEY": "p" * 32,
    "REDIS_PASSWORD": "r" * 32,
    "CORS_ORIGINS": "https://app.example.com, http://localhost:5173",
    "ENFORCE_HTTPS": "false",
    "RATE_LIMIT_PER_MINUTE": "100",
    "LOGIN_RATE_LIMIT_PER_MINUTE": "10",
    "PARTNER_RATE_LIMIT_PER_MINUTE": "60",
}


@pytest.fixture
def keys(tmp_path):
    (tmp_path / "key-1.pem").write_text("-----BEGIN PUBLIC KEY-----\nAAA\n")
    (tmp_path / "key-2.pem").write_text("-----BEGIN PUBLIC KEY-----\nBBB\n")
    return tmp_path


def load(keys, **env):
    return yaml.safe_load(render(TEMPLATE, ENV | env, keys))


def plugins(config, name):
    owners = [config, *config["routes"], *config["services"]]
    owners += [route for service in config["services"] for route in service["routes"]]
    return [p for owner in owners for p in owner.get("plugins", []) if p["name"] == name]


def test_secrets_with_special_characters_survive(keys):
    secret = 'quote" colon: hash# back\\slash \\1 __X__' + "x" * 20
    config = load(keys, PARTNER_API_KEY=secret)
    assert config["consumers"][1]["keyauth_credentials"][0]["key"] == secret


def test_every_public_key_becomes_a_credential(keys):
    credentials = load(keys)["consumers"][0]["jwt_secrets"]
    assert [c["key"] for c in credentials] == ["key-1", "key-2"]
    assert {c["algorithm"] for c in credentials} == {"RS256"}


def test_rate_limits_are_shared_through_redis(keys):
    limits = plugins(load(keys), "rate-limiting")
    assert sorted(p["config"]["minute"] for p in limits) == [10, 60, 100]
    assert {p["config"]["policy"] for p in limits} == {"redis"}


def test_enforcing_https_closes_plain_http_and_adds_hsts(keys):
    config = load(keys, ENFORCE_HTTPS="true")
    routes = [route for service in config["services"] for route in service["routes"]]
    assert all(route["protocols"] == ["https"] for route in routes)
    headers = plugins(config, "response-transformer")[0]["config"]["add"]["headers"]
    assert any(h.startswith("Strict-Transport-Security:") for h in headers)


@pytest.mark.parametrize(
    "env",
    [
        {"PARTNER_API_KEY": "short"},
        {"PARTNER_API_KEY": "REPLACE_WITH_RANDOM_VALUE_0123456789"},
        {"REDIS_PASSWORD": ""},
        {"CORS_ORIGINS": ""},
        {"CORS_ORIGINS": "*"},
        {"CORS_ORIGINS": "https://.*"},
        {"RATE_LIMIT_PER_MINUTE": "0"},
        {"ENFORCE_HTTPS": "maybe"},
    ],
)
def test_unsafe_settings_are_refused(keys, env):
    with pytest.raises(SystemExit):
        load(keys, **env)


def test_missing_or_private_keys_are_refused(keys, tmp_path_factory):
    with pytest.raises(SystemExit):
        load(tmp_path_factory.mktemp("empty"))
    (keys / "oops.pem").write_text("-----BEGIN PRIVATE KEY-----\n")
    with pytest.raises(SystemExit):
        load(keys)
