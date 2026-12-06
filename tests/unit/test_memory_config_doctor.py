import pytest

from eliza.core.config import ElizaConfig, MemoryConfig, load_config
from eliza.core.errors import ConfigError, EmbedderUnavailable
from eliza.doctor import Check, check_embedder, check_sqlite_vec, run_checks
from eliza.memory.embedding import FastEmbedEmbedder, HashEmbedder, build_embedder, fastembed_dim


def test_memory_defaults_are_fail_closed():
    cfg = MemoryConfig()
    assert cfg.enabled and cfg.embedder == "fastembed"
    assert cfg.allow_model_download is False  # the hub never downloads on its own
    assert cfg.dedupe_similarity == 0.92
    assert cfg.min_vector_similarity == 0.60  # calibrated for bge-small-en-v1.5 on BOSS's machine
    assert ElizaConfig().memory == cfg


@pytest.mark.parametrize("name", ["../evil.db", "a/b.db", "", ".hidden", "x" * 65, "sp ace.db"])
def test_db_file_must_be_a_plain_file_name(name):
    with pytest.raises(ValueError):
        MemoryConfig(db_file=name)


def test_memory_config_validation():
    with pytest.raises(ValueError):
        MemoryConfig(default_k=10, max_k=5)
    with pytest.raises(ValueError):
        MemoryConfig(dedupe_similarity=0.2)
    with pytest.raises(ValueError):
        MemoryConfig(unknown_key=1)


def test_yaml_memory_section_and_example_config(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("memory:\n  embedder: hash\n  min_words: 2\n", encoding="utf-8")
    cfg = load_config(path, env={})
    assert cfg.memory.embedder == "hash" and cfg.memory.min_words == 2
    assert load_config("config/eliza.example.yaml", env={}).memory.embedder == "fastembed"
    bad = tmp_path / "bad.yaml"
    bad.write_text("memory:\n  embedder: openai\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(bad, env={})


def test_hash_embedder_is_deterministic_normalised_and_lexical():
    emb = HashEmbedder()
    a, b = emb.embed(["I like Python programming", "I like Python programming"])
    assert a == b and len(a) == emb.dim
    assert abs(sum(x * x for x in a) - 1.0) < 1e-9

    def cos(x, y):
        return sum(p * q for p, q in zip(x, y, strict=True))

    related, unrelated = emb.embed(["python programming language", "weekly lab record deadline"])
    assert cos(a, related) > cos(a, unrelated)


def test_fastembed_dim_lookup_needs_no_download_and_rejects_unknown_models():
    assert fastembed_dim("BAAI/bge-small-en-v1.5") == 384
    with pytest.raises(EmbedderUnavailable, match="unsupported"):
        fastembed_dim("no/such-model")


def test_fastembed_refuses_to_download_by_default(tmp_path):
    embedder = FastEmbedEmbedder("BAAI/bge-small-en-v1.5", tmp_path / "models")
    assert embedder.id == "fastembed:BAAI/bge-small-en-v1.5" and embedder.dim == 384
    with pytest.raises(EmbedderUnavailable, match="fetch-model"):
        embedder.embed(["hello world"])


def test_build_embedder_selection(tmp_path):
    assert isinstance(build_embedder(MemoryConfig(embedder="hash"), tmp_path), HashEmbedder)
    real = build_embedder(MemoryConfig(), tmp_path)
    assert isinstance(real, FastEmbedEmbedder)
    assert real._cache_dir == tmp_path / "models"  # noqa: SLF001
    custom = build_embedder(MemoryConfig(model_cache_dir=tmp_path / "cache"), tmp_path)
    assert custom._cache_dir == tmp_path / "cache"  # noqa: SLF001


def test_doctor_sqlite_vec_check():
    result = check_sqlite_vec()
    assert result.ok and "FTS5" in result.detail


def test_doctor_embedder_check_reports_missing_model(tmp_path):
    result = check_embedder(ElizaConfig(data_dir=tmp_path))
    assert not result.ok
    assert "fetch-model" in result.detail
    assert check_embedder(ElizaConfig(data_dir=tmp_path, memory=MemoryConfig(embedder="hash"))).ok


def test_run_checks_includes_memory_checks_only_when_asked():
    names = [c.name for c in run_checks()]
    assert "sqlite_vec" in names and "embedder" not in names
    assert isinstance(run_checks(memory=True)[-1], Check)
    assert run_checks(memory=True)[-1].name == "embedder"
