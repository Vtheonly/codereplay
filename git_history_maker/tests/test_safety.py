"""Tests for the safety layer: secret detection, path checks, binary handling."""

from __future__ import annotations

from pathlib import Path

import pytest

from git_history_maker.core.models import (
    FileInfo,
    FileRejection,
    Language,
    FileRole,
    CreateBinaryFile,
    OperationType,
)
from git_history_maker.safety import (
    SafetyFilter,
    SafetyFilterConfig,
    SecretPattern,
    DEFAULT_SECRET_PATTERNS,
)


def _make_file_info(
    relative_path: str,
    *,
    absolute_path: str | None = None,
    is_binary: bool = False,
    size_bytes: int = 100,
    line_count: int = 5,
) -> FileInfo:
    return FileInfo(
        relative_path=relative_path,
        absolute_path=absolute_path or f"/src/{relative_path}",
        language=Language.PYTHON,
        role=FileRole.FEATURE,
        size_bytes=size_bytes,
        line_count=line_count,
        chunks=(),
        is_binary=is_binary,
    )


# ---------------------------------------------------------------------- #
# SecretPattern
# ---------------------------------------------------------------------- #


def test_secret_pattern_requires_exactly_one_matcher() -> None:
    with pytest.raises(ValueError):
        SecretPattern(name="bad", reason="x", filename_glob="*.env", content_regex="foo")
    with pytest.raises(ValueError):
        SecretPattern(name="bad2", reason="x")


def test_secret_pattern_filename_glob_matches() -> None:
    p = SecretPattern(name="env", reason="secret_env", filename_glob=".env")
    assert p.matches(".env", "")
    assert p.matches("config/.env", "")
    assert not p.matches("main.py", "")


def test_secret_pattern_content_regex_matches() -> None:
    p = SecretPattern(
        name="aws", reason="secret_aws",
        content_regex=r"AKIA[0-9A-Z]{16}",
    )
    assert p.matches("config.py", "aws_key = AKIAIOSFODNN7EXAMPLE")
    assert not p.matches("config.py", "nothing here")


def test_default_patterns_include_known_secrets() -> None:
    names = {p.name for p in DEFAULT_SECRET_PATTERNS}
    assert "env_file" in names
    assert "id_rsa" in names
    assert "pem_files" in names
    assert "aws_access_key" in names
    assert "github_token" in names
    assert "pem_block" in names


# ---------------------------------------------------------------------- #
# SafetyFilter — filename-based detection
# ---------------------------------------------------------------------- #


def test_filter_rejects_env_file() -> None:
    f = SafetyFilter()
    report = f.audit([_make_file_info(".env")])
    assert report.rejected_count == 1
    assert report.accepted_count == 0
    assert report.rejected[0].reason == "secret_env_file"


def test_filter_rejects_id_rsa() -> None:
    f = SafetyFilter()
    report = f.audit([_make_file_info("id_rsa")])
    assert report.rejected_count == 1
    assert "private_key" in report.rejected[0].reason


def test_filter_rejects_pem_file() -> None:
    f = SafetyFilter()
    report = f.audit([_make_file_info("server.pem")])
    assert report.rejected_count == 1


def test_filter_accepts_normal_python_file() -> None:
    f = SafetyFilter()
    report = f.audit([_make_file_info("src/main.py")])
    assert report.accepted_count == 1
    assert report.rejected_count == 0


def test_filter_rejects_credentials_json() -> None:
    f = SafetyFilter()
    report = f.audit([_make_file_info("credentials.json")])
    assert report.rejected_count == 1


# ---------------------------------------------------------------------- #
# SafetyFilter — content-based detection
# ---------------------------------------------------------------------- #


def test_filter_rejects_aws_key_in_content(tmp_path: Path) -> None:
    secret_file = tmp_path / "config.py"
    secret_file.write_text('AWS_KEY = "AKIAIOSFODNN7EXAMPLE"\n', encoding="utf-8")
    info = _make_file_info("config.py", absolute_path=str(secret_file))
    f = SafetyFilter()
    report = f.audit([info])
    assert report.rejected_count == 1
    assert "aws" in report.rejected[0].reason


def test_filter_rejects_pem_block_in_content(tmp_path: Path) -> None:
    secret_file = tmp_path / "keys.txt"
    secret_file.write_text(
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA...\n-----END RSA PRIVATE KEY-----\n",
        encoding="utf-8",
    )
    info = _make_file_info("keys.txt", absolute_path=str(secret_file))
    f = SafetyFilter()
    report = f.audit([info])
    assert report.rejected_count == 1
    assert "private_key" in report.rejected[0].reason


def test_filter_rejects_github_token_in_content(tmp_path: Path) -> None:
    secret_file = tmp_path / "ci.yml"
    secret_file.write_text(
        'token: ghp_abcdefghijklmnopqrstuvwxyz0123456789\n', encoding="utf-8"
    )
    info = _make_file_info("ci.yml", absolute_path=str(secret_file))
    f = SafetyFilter()
    report = f.audit([info])
    assert report.rejected_count == 1


def test_filter_skips_content_scan_for_binary(tmp_path: Path) -> None:
    # Binary files should NOT be content-scanned (regex on bytes is unreliable).
    # They are accepted (subject to filename rules) and flagged is_binary.
    binary_file = tmp_path / "image.png"
    binary_file.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00AKIAIOSFODNN7EXAMPLE")
    info = _make_file_info("image.png", absolute_path=str(binary_file), is_binary=True)
    f = SafetyFilter()
    report = f.audit([info])
    # .png matches the ignore_patterns in the scanner, but the safety filter
    # itself doesn't filter by extension — only by secret rules. So it should
    # be accepted (no secret rule matches the filename "image.png").
    assert report.accepted_count == 1


# ---------------------------------------------------------------------- #
# SafetyFilter — path safety
# ---------------------------------------------------------------------- #


def test_filter_rejects_path_escape() -> None:
    f = SafetyFilter()
    report = f.audit([_make_file_info("../../etc/passwd")])
    assert report.rejected_count == 1
    assert report.rejected[0].reason == "path_escape"


def test_filter_rejects_absolute_path() -> None:
    f = SafetyFilter()
    report = f.audit([_make_file_info("/etc/passwd")])
    assert report.rejected_count == 1
    assert report.rejected[0].reason == "path_absolute"


def test_filter_skip_path_check_disables_check() -> None:
    f = SafetyFilter(config=SafetyFilterConfig(skip_path_check=True))
    report = f.audit([_make_file_info("../../etc/passwd")])
    # Path check skipped, and "../../etc/passwd" doesn't match any secret rule.
    assert report.accepted_count == 1


def test_filter_skip_secret_scan_disables_secret_check() -> None:
    f = SafetyFilter(config=SafetyFilterConfig(skip_secret_scan=True))
    report = f.audit([_make_file_info(".env")])
    assert report.accepted_count == 1


# ---------------------------------------------------------------------- #
# SafetyFilter — mixed audit
# ---------------------------------------------------------------------- #


def test_filter_mixed_audit_separates_correctly(tmp_path: Path) -> None:
    good_file = tmp_path / "main.py"
    good_file.write_text("print('hello')\n", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("SECRET=abc123\n", encoding="utf-8")

    files = [
        _make_file_info("main.py", absolute_path=str(good_file)),
        _make_file_info(".env", absolute_path=str(env_file)),
    ]
    f = SafetyFilter()
    report = f.audit(files)
    assert report.accepted_count == 1
    assert report.rejected_count == 1
    accepted_paths = {f.relative_path for f in report.accepted}
    rejected_paths = {r.relative_path for r in report.rejected}
    assert "main.py" in accepted_paths
    assert ".env" in rejected_paths


def test_safety_report_rejection_reasons_unique() -> None:
    f = SafetyFilter()
    report = f.audit([
        _make_file_info(".env"),
        _make_file_info("id_rsa"),
        _make_file_info("server.pem"),
    ])
    reasons = set(report.rejection_reasons)
    # All three should be secret rejections but may share the same reason slug
    # (e.g. .env → secret_env_file, id_rsa → secret_private_key, .pem → secret_private_key).
    assert len(reasons) >= 1


# ---------------------------------------------------------------------- #
# Custom patterns
# ---------------------------------------------------------------------- #


def test_custom_pattern_extends_catalog() -> None:
    custom = SecretPattern(
        name="custom_token",
        reason="secret_custom",
        content_regex=r"MY_TOKEN_[A-Z0-9]{32}",
    )
    f = SafetyFilter(
        config=SafetyFilterConfig(extra_secret_patterns=(custom,)),
    )
    # The custom pattern should now be in the active set.
    names = {p.name for p in f._patterns}
    assert "custom_token" in names
