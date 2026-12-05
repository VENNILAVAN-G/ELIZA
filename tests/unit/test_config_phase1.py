import pytest

from eliza.core.config import ElizaConfig, ProviderSpec, RouterConfig, load_config
from eliza.core.credentials import get_secret
from eliza.core.errors import ConfigError


def spec(**overrides):
    base = {
        "name": "p",
        "kind": "openai_compat",
        "base_url": "https://api.example.com/v1",
        "api_key_env": "P_KEY",
        "models": {"fast": "m"},
    }
    return ProviderSpec(**{**base, **overrides})


def test_defaults_are_fail_closed_and_valid():
    config = ElizaConfig()
    assert config.privacy.default_private is True
    assert config.router.chain == ["groq", "gemini", "openrouter", "ollama"]
    assert config.router.spec("ollama").local is True
    assert all(p.base_url.startswith("https://") for p in config.router.providers if not p.local)


def test_cloud_provider_must_use_https():
    with pytest.raises(ValueError, match="https"):
        spec(base_url="http://api.example.com/v1")


def test_cloud_provider_needs_a_key_slot():
    with pytest.raises(ValueError, match="api_key_env"):
        spec(api_key_env=None)


def test_local_provider_must_be_loopback():
    with pytest.raises(ValueError, match="loopback"):
        spec(local=True, kind="ollama", base_url="http://192.168.1.10:11434", api_key_env=None)
    with pytest.raises(ValueError, match="loopback"):
        spec(local=True, kind="ollama", base_url="http://localhost.evil.example", api_key_env=None)
    ok = spec(local=True, kind="ollama", base_url="http://localhost:11434", api_key_env=None)
    assert ok.local


def test_ollama_must_be_local():
    with pytest.raises(ValueError, match="ollama"):
        spec(kind="ollama")


def test_models_need_a_fast_tier_and_names_are_restricted():
    with pytest.raises(ValueError, match="fast"):
        spec(models={"deep": "m"})
    with pytest.raises(ValueError):
        spec(name="Bad Name!")


def test_unknown_fields_are_rejected():
    with pytest.raises(ValueError):
        spec(verify_tls=False)


def test_chain_must_reference_known_unique_providers():
    with pytest.raises(ValueError, match="unknown"):
        RouterConfig(chain=["nope"])
    with pytest.raises(ValueError, match="duplicate"):
        RouterConfig(providers=[spec(), spec()], chain=["p"])


def test_yaml_can_override_router_chain_and_privacy(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text(
        "router:\n  chain: [ollama]\n  max_continuations: 5\nprivacy:\n  default_private: false\n",
        encoding="utf-8",
    )
    config = load_config(path, env={})
    assert config.router.chain == ["ollama"]
    assert config.router.max_continuations == 5
    assert config.privacy.default_private is False


def test_invalid_yaml_values_are_config_errors(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("router:\n  max_continuations: 99\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path, env={})


def test_example_config_loads():
    config = load_config("config/eliza.example.yaml", env={})
    assert config.hub.host == "127.0.0.1"
    assert config.privacy.default_private is True


def test_secret_lookup_prefers_environment(monkeypatch):
    monkeypatch.setattr("eliza.core.credentials.keyring.get_password", lambda *_: "from-keyring")
    assert get_secret("X", env={"X": "  from-env  "}) == "from-env"
    assert get_secret("X", env={}) == "from-keyring"
    assert get_secret("X", env={"X": "   "}) == "from-keyring"


def test_secret_lookup_survives_missing_keyring_backend(monkeypatch):
    from keyring.errors import NoKeyringError

    def boom(*_):
        raise NoKeyringError("no backend")

    monkeypatch.setattr("eliza.core.credentials.keyring.get_password", boom)
    assert get_secret("X", env={}) is None
