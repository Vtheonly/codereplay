"""Tests for the configuration layer."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from git_history_maker.config import PipelineConfig, Defaults
from git_history_maker.exceptions import ConfigError


def test_defaults_values() -> None:
    assert Defaults.commit_count_target == 40
    assert Defaults.chunk_size == 25
    assert Defaults.chunking_strategy == "block"
    assert Defaults.ordering_strategy == "role"
    # Defaults is a frozen dataclass; instances cannot be mutated.
    instance = Defaults()
    with pytest.raises(Exception):
        instance.commit_count_target = 99  # type: ignore[misc]


def test_default_config_validates() -> None:
    cfg = PipelineConfig(source=".", target="out")
    cfg.validate()


def test_from_args_ignores_none() -> None:
    cfg = PipelineConfig.from_args(
        {
            "source": "/a",
            "target": "/b",
            "commits": None,
            "seed": 42,
        }
    )
    assert cfg.source == "/a"
    assert cfg.target == "/b"
    assert cfg.commit_count_target == Defaults.commit_count_target
    assert cfg.seed == 42


def test_with_overrides_rejects_unknown_keys() -> None:
    cfg = PipelineConfig(source=".", target="out")
    with pytest.raises(ConfigError):
        cfg.with_overrides(nonexistent_field=123)


def test_with_overrides_coerces_lists_to_tuples() -> None:
    cfg = PipelineConfig(source=".", target="out")
    new = cfg.with_overrides(ignore_dirs=["a", "b"])
    assert new.ignore_dirs == ("a", "b")
    assert isinstance(new.ignore_dirs, tuple)


def test_validate_catches_inconsistencies() -> None:
    cfg = PipelineConfig(source="", target="out", commit_count_target=-1)
    with pytest.raises(ConfigError) as exc_info:
        cfg.validate()
    assert "errors" in str(exc_info.value)


def test_config_loader_reads_json(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "source": str(tmp_path),
                "target": str(tmp_path / "out"),
                "commit_count_target": 7,
                "seed": 99,
            }
        ),
        encoding="utf-8",
    )
    cfg = PipelineConfig.__module__  # placeholder to ensure import works
    from git_history_maker.config import ConfigLoader

    loaded = ConfigLoader.load(config_path)
    assert loaded.commit_count_target == 7
    assert loaded.seed == 99


def test_config_loader_missing_file(tmp_path: Path) -> None:
    from git_history_maker.config import ConfigLoader

    with pytest.raises(ConfigError):
        ConfigLoader.load(tmp_path / "does_not_exist.json")
