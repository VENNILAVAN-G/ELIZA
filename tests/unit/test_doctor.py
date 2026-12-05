from eliza.core.config import ElizaConfig
from eliza.doctor import (
    Check,
    check_audit,
    check_data_dir,
    check_node,
    check_python,
    format_report,
    run_checks,
)


def test_python_check_reflects_runtime():
    assert check_python().name == "python"


def test_data_dir_and_audit_checks(tmp_path):
    cfg = ElizaConfig(data_dir=tmp_path / "d")
    assert check_data_dir(cfg).ok
    assert check_audit(cfg).ok


def test_node_check_handles_missing(monkeypatch):
    monkeypatch.setattr("eliza.doctor.shutil.which", lambda _name: None)
    result = check_node()
    assert not result.ok
    assert "not found" in result.detail


def test_run_checks_reports_bad_config(monkeypatch):
    monkeypatch.setenv("ELIZA_HOST", "0.0.0.0")  # noqa: S104
    results = run_checks()
    assert len(results) == 1
    assert results[0].name == "config"
    assert not results[0].ok


def test_format_report_counts():
    text = format_report([Check("a", True, "x"), Check("b", False, "y")])
    assert "[PASS] a" in text
    assert "[FAIL] b" in text
    assert "1/2 checks passed" in text


def test_ollama_check_reports_model_presence(monkeypatch):
    import httpx

    from eliza.doctor import check_ollama

    def fake_get(url, timeout, trust_env):
        assert url == "http://127.0.0.1:11434/api/tags"
        return httpx.Response(
            200, json={"models": [{"name": "qwen2.5:3b"}]}, request=httpx.Request("GET", url)
        )

    monkeypatch.setattr("eliza.doctor.httpx.get", fake_get)
    assert check_ollama(ElizaConfig()).ok


def test_ollama_check_explains_missing_model_and_server(monkeypatch):
    import httpx

    from eliza.doctor import check_ollama

    def empty(url, timeout, trust_env):
        return httpx.Response(200, json={"models": []}, request=httpx.Request("GET", url))

    monkeypatch.setattr("eliza.doctor.httpx.get", empty)
    missing = check_ollama(ElizaConfig())
    assert not missing.ok
    assert "ollama pull qwen2.5:3b" in missing.detail

    def down(url, timeout, trust_env):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr("eliza.doctor.httpx.get", down)
    unreachable = check_ollama(ElizaConfig())
    assert not unreachable.ok
    assert "ollama serve" in unreachable.detail


def test_provider_key_check_never_prints_key_values(monkeypatch):
    from eliza.doctor import check_provider_keys

    monkeypatch.setattr(
        "eliza.doctor.get_secret", lambda name: "super-secret" if name == "GROQ_API_KEY" else None
    )
    result = check_provider_keys(ElizaConfig())
    assert result.ok
    assert "groq=set" in result.detail
    assert "gemini=not set" in result.detail
    assert "super-secret" not in result.detail
