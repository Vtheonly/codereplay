"""Catalog of secret-detection patterns.

The patterns are intentionally conservative: it is much worse to silently
commit a real secret than to skip a borderline file. Each pattern carries
a stable ``reason`` slug so rejections are machine-classifiable.

Two kinds of patterns are supported:

* **Filename patterns** — matched against the file's relative path
  (case-insensitive). These catch well-known secret-bearing filenames
  like ``.env``, ``id_rsa``, ``credentials.json``.
* **Content patterns** — compiled regexes matched against a small sample
  of the file's text. These catch inline secrets such as AWS access keys,
  GitHub tokens, and private key blocks.

The default catalog (:data:`DEFAULT_SECRET_PATTERNS`) is populated below
and exposed at the package level for easy inspection / extension.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Iterable


@dataclass(frozen=True)
class SecretPattern:
    """A single secret-detection rule.

    Exactly one of ``filename_glob`` / ``filename_regex`` /
    ``content_regex`` must be set. The first non-None one is applied.
    """

    name: str
    reason: str  # stable slug, e.g. "secret_env_file"
    filename_glob: str | None = None
    filename_regex: str | None = None
    content_regex: str | None = None
    description: str = ""

    def __post_init__(self) -> None:
        provided = sum(
            1 for v in (self.filename_glob, self.filename_regex, self.content_regex) if v
        )
        if provided != 1:
            raise ValueError(
                f"SecretPattern {self.name!r} must define exactly one "
                f"matcher (got {provided})"
            )

    # ------------------------------------------------------------------ #
    # Compilation
    # ------------------------------------------------------------------ #

    def compiled(self) -> re.Pattern[str] | None:
        """Return a compiled regex for filename_regex / content_regex, else None."""

        if self.filename_regex:
            return re.compile(self.filename_regex, re.IGNORECASE)
        if self.content_regex:
            return re.compile(self.content_regex, re.MULTILINE)
        return None

    def matches(self, relative_path: str, sample: str) -> bool:
        """Return True if this pattern matches the file.

        ``sample`` is the first ~4 KiB of file content; it may be empty
        for binary files (which are handled by a separate ``binary``
        rejection reason).

        For ``filename_glob`` patterns, matching is path-aware: the
        pattern matches if it matches the full relative path *or* the
        basename. This lets ``.env`` match both ``.env`` and
        ``config/.env``.
        """

        import fnmatch
        import os

        if self.filename_glob:
            lowered = relative_path.lower()
            glob_lower = self.filename_glob.lower()
            basename = os.path.basename(lowered)
            return (
                fnmatch.fnmatch(lowered, glob_lower)
                or fnmatch.fnmatch(basename, glob_lower)
            )
        if self.filename_regex:
            return bool(self.compiled().search(relative_path))
        if self.content_regex:
            return bool(self.compiled().search(sample))
        return False


# ---------------------------------------------------------------------- #
# Default pattern catalog
# ---------------------------------------------------------------------- #


def _build_default_patterns() -> tuple[SecretPattern, ...]:
    """Return the project's default secret-detection catalog.

    The catalog is built once at import time and exposed as
    :data:`DEFAULT_SECRET_PATTERNS`. Users can extend or override it via
    :class:`SafetyFilterConfig.extra_secret_patterns`.
    """

    patterns: list[SecretPattern] = []

    # --- Filename-based rules -----------------------------------------
    filename_rules: list[tuple[str, str, str, str]] = [
        # (name, glob, reason, description)
        ("env_file", ".env", "secret_env_file", ".env / .env.* files commonly hold secrets"),
        ("env_local", ".env.local", "secret_env_file", "Local environment override file"),
        ("env_production", ".env.production", "secret_env_file", "Production environment file"),
        ("env_development", ".env.development", "secret_env_file", "Development environment file"),
        ("id_rsa", "id_rsa", "secret_private_key", "SSH private key"),
        ("id_dsa", "id_dsa", "secret_private_key", "SSH DSA private key"),
        ("id_ecdsa", "id_ecdsa", "secret_private_key", "SSH ECDSA private key"),
        ("id_ed25519", "id_ed25519", "secret_private_key", "SSH Ed25519 private key"),
        ("pem_files", "*.pem", "secret_private_key", "PEM-encoded private key / certificate"),
        ("key_files", "*.key", "secret_private_key", "Private key file"),
        ("ppk_files", "*.ppk", "secret_private_key", "PuTTY private key file"),
        ("p12_files", "*.p12", "secret_private_key", "PKCS#12 key store"),
        ("pfx_files", "*.pfx", "secret_private_key", "PFX key store"),
        ("keystore_jks", "*.jks", "secret_keystore", "Java KeyStore"),
        ("keystore_keystore", "*keystore*", "secret_keystore", "Java KeyStore (variant)"),
        ("credentials_json", "credentials.json", "secret_credentials", "Generic credentials file"),
        ("credentials_yaml", "credentials.yaml", "secret_credentials", "Generic credentials file"),
        ("credentials_yml", "credentials.yml", "secret_credentials", "Generic credentials file"),
        ("htpasswd", ".htpasswd", "secret_credentials", "HTTP basic-auth credentials"),
        ("netrc", ".netrc", "secret_credentials", "netrc credentials file"),
        ("npmrc", ".npmrc", "secret_credentials", "NPM auth token file"),
        ("pypirc", ".pypirc", "secret_credentials", "PyPI upload credentials"),
        ("docker_cfg", ".docker", "secret_credentials", "Docker config directory"),
        ("aws_cli", "credentials", "secret_credentials", "AWS CLI credentials file (by name)"),
        ("gcloud_key", "*.service-account.json", "secret_credentials", "GCP service account key"),
        ("kubeconfig", "kubeconfig", "secret_credentials", "Kubernetes config (may embed tokens)"),
        ("git_credentials", ".git-credentials", "secret_credentials", "Git stored credentials"),
        ("git_config", ".gitconfig", "secret_credentials", "Git config (may embed tokens)"),
        ("dsa_pem", "*_dsa.pem", "secret_private_key", "DSA PEM private key"),
        ("rsa_pem", "*_rsa.pem", "secret_private_key", "RSA PEM private key"),
    ]
    for name, glob, reason, desc in filename_rules:
        patterns.append(
            SecretPattern(
                name=name,
                reason=reason,
                filename_glob=glob,
                description=desc,
            )
        )

    # --- Content-based rules (regexes matched against the file body) --
    content_rules: list[tuple[str, str, str, str]] = [
        # (name, regex, reason, description)
        (
            "pem_block",
            r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----",
            "secret_private_key",
            "PEM private key block anywhere in the file",
        ),
        (
            "aws_access_key",
            r"AKIA[0-9A-Z]{16}",
            "secret_aws_key",
            "AWS access key ID format",
        ),
        (
            "aws_secret_key",
            r"(?i)aws(?:_)?secret(?:_)?access(?:_)?key['\"\s:=]+[A-Za-z0-9/+=]{40}",
            "secret_aws_key",
            "AWS secret access key assignment",
        ),
        (
            "github_token",
            r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b",
            "secret_github_token",
            "GitHub personal access / OAuth / app token",
        ),
        (
            "github_legacy_token",
            r"\b[a-f0-9]{40}\b(?=.*github)",
            "secret_github_token",
            "Legacy 40-char GitHub token near 'github' context",
        ),
        (
            "slack_token",
            r"xox[abp]-[A-Za-z0-9-]{10,}",
            "secret_slack_token",
            "Slack token",
        ),
        (
            "stripe_key",
            r"(?:sk|pk|rk)_(?:test_|live_)?[A-Za-z0-9]{24,}",
            "secret_stripe_key",
            "Stripe API key",
        ),
        (
            "google_api_key",
            r"AIza[0-9A-Za-z\-_]{35}",
            "secret_google_api_key",
            "Google API key",
        ),
        (
            "jwt_token",
            r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b",
            "secret_jwt",
            "Encoded JWT (header.payload.signature)",
        ),
        (
            "generic_password_assignment",
            r"(?i)(?:password|passwd|pwd)\s*[:=]\s*['\"](?!\s)['\"]*[^\s'\"]{4,}['\"]",
            "secret_inline_password",
            "Inline 'password: ...' style assignment",
        ),
        (
            "generic_token_assignment",
            r"(?i)(?:api[_-]?key|auth[_-]?token|access[_-]?token|secret[_-]?key)\s*[:=]\s*['\"][A-Za-z0-9_\-]{12,}['\"]",
            "secret_inline_token",
            "Inline 'api_key: ...' / 'auth_token: ...' assignment",
        ),
    ]
    for name, regex, reason, desc in content_rules:
        patterns.append(
            SecretPattern(
                name=name,
                reason=reason,
                content_regex=regex,
                description=desc,
            )
        )

    return tuple(patterns)


DEFAULT_SECRET_PATTERNS: tuple[SecretPattern, ...] = _build_default_patterns()


def merge_patterns(
    *collections: Iterable[SecretPattern],
) -> tuple[SecretPattern, ...]:
    """Merge multiple pattern collections, deduplicating by ``name``."""

    seen: dict[str, SecretPattern] = {}
    for collection in collections:
        for p in collection:
            seen[p.name] = p
    return tuple(seen.values())
