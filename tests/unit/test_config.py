import pytest

from eliza.core.config import ElizaConfig, HubConfig, load_config
from eliza.core.errors import ConfigError


def test_defaults_bind_loopback():
    assert load_config(env={}).hub.host == "127.0.0.1"


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.5", "8.8.8.8", "example.com", "::"])  # noqa: S104
def test_unsafe_hosts_rejected(host):
    with pytest.raises(ConfigError):
        load_config(env={"ELIZA_HOST": host})


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "100.101.102.103"])
def test_safe_hosts_accepted(host):
    assert ElizaConfig(hub=HubConfig(host=host)).hub.host == host


def test_yaml_and_env_override(tmp_path):
    cfg = tmp_path / "c.yaml"
    cfg.write_text("hub:\n  port: 9000\ndata_dir: x\n", encoding="utf-8")
    loaded = load_config(cfg, env={"ELIZA_PORT": "9100"})
    assert loaded.hub.port == 9100
    assert str(loaded.data_dir) == "x"


def test_missing_file_is_config_error(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.yaml", env={})


def test_invalid_port_rejected():
    with pytest.raises(ConfigError):
        load_config(env={"ELIZA_PORT": "70000"})


def test_non_mapping_config_rejected(tmp_path):
    cfg = tmp_path / "c.yaml"
    cfg.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(cfg, env={})
