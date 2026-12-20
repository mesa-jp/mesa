"""
Repository secret / API key leak scanner for MeSA.

Uses only the Python standard library so it can run directly in CI before
dependency installation or locally before pushing changes.

Checks covered:
  - Known API key / token prefixes (Google AIza/AQ/ya29, Amazon Bedrock ABSK,
    AWS AKIA/ASIA/AWS_SECRET_ACCESS_KEY, Anthropic sk-ant-, OpenAI sk-,
    GitHub tokens, PEM private keys)
  - AmiVoice-specific patterns (u=<hex>, hardcoded appkey assignments)
  - Prefix-less 32-128 char hex strings (e.g. accidentally pasted AmiVoice
    APPKEY values), excluding tests/ and explicitly allowlisted public hashes
    recorded in THIRD_PARTY_NOTICES.md / upstream license files.

Exit codes:
  0: Clean (no unapproved matches found)
  1: Potential secret(s) detected
  2: Usage or git invocation error
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

TEXT_EXTENSIONS = {
    ".py",
    ".md",
    ".txt",
    ".json",
    ".yml",
    ".yaml",
    ".spec",
    ".bat",
    ".ps1",
    ".sh",
    ".html",
    ".css",
    ".js",
    ".svg",
    ".toml",
    ".cfg",
    ".ini",
    ".env",
}

ALWAYS_SCAN_FILENAMES = {
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    "dockerfile",
}

ALLOW_MARKER_RE = re.compile(r"check-secrets:\s*allow", re.IGNORECASE)

STRONG_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Google API Key (AIza...)", re.compile(r"AIza[0-9A-Za-z\-_]{20,}")),
    ("Google Auth Key (AQ....)", re.compile(r"\bAQ\.[0-9A-Za-z\-_]{10,}")),
    ("Google OAuth Token (ya29....)", re.compile(r"\bya29\.[0-9A-Za-z\-_]{10,}")),
    ("Amazon Bedrock API Key (ABSK...)", re.compile(r"\bABSK[A-Za-z0-9._~+/=-]{8,}")),
    (
        "Bedrock/Mantle Named Key",
        re.compile(r"\b(?:BedrockAPIKey|MantleApiKey)-[A-Za-z0-9]{4,}"),
    ),
    ("AWS Access Key ID (AKIA/ASIA...)", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "AWS Secret Access Key assignment",
        re.compile(r"""(?i)\baws_secret_access_key\s*[:=]\s*["']?[A-Za-z0-9/+=]{30,}"""),
    ),
    ("Anthropic API Key (sk-ant-...)", re.compile(r"\bsk-ant-[A-Za-z0-9\-_]{12,}")),
    ("OpenAI API Key (sk-...)", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{24,}")),
    (
        "GitHub Token",
        re.compile(
            r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
        ),
    ),
    (
        "Private Key Block",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"),
    ),
    ("AmiVoice u= query parameter", re.compile(r"(?i)\bu=[0-9a-fA-F]{16,}")),
    (
        "Hardcoded AmiVoice key assignment",
        re.compile(
            r"""(?i)(?:appkey|amivoice[_-]?api[_-]?key|amivoice[_-]?key)\s*[:=]\s*["'][0-9a-fA-F]{24,}["']"""
        ),
    ),
]

BARE_HEX_PATTERN = re.compile(r"\b[0-9a-fA-F]{32,128}\b")

# Verified public checksums / upstream identifiers intentionally committed in
# THIRD_PARTY_NOTICES.md and third-party license files. Keep lowercase.
KNOWN_PUBLIC_HEX: frozenset[str] = frozenset(
    {
        # THIRD_PARTY_NOTICES.md: bundled Opus / Ogg DLL SHA-256 checksums
        "e157ee7a407de44722f5fc95c3ad21f6d8ba4512cc4c4cb19b5d4ee280c30116",  # libogg.dll
        "5fa25b62f72f880acf420120d8ca32d31997620cadaab26ae798d13355012d1b",  # opus.dll
        "f0ef22a144fbdc71b0565a01015c721d0ef41c276bee43bbf0157401427a9d7a",  # opusenc.dll
        # THIRD_PARTY_NOTICES.md: official PyPI PyOgg wheel URL segment & SHA-256
        "34b6b82684f26e517f6947d9c1d43e64dbf1630954f284ffd9912f4c46c8",
        "40f79b288b3a667309890885f4cf53371163b7dae17eb17567fb24ab467eca26",
        # THIRD_PARTY_NOTICES.md: bundled certifi source archive SHA-256
        "741e2c3b351ddf169a738da9f2c048608ff7f2c5cc02f1ebc6b118bb090d5d55",
        # THIRD_PARTY_NOTICES.md: OpenSSL & Expat upstream license file SHA-256
        "7d5450cb2d142651b8afa315b5f238efc805dad827d91ba367d8516bc9d49e7a",
        "31b15de82aa19a845156169a17a5488bf597e561b2c318d159ed583139b25e87",
        # licenses/third_party/numpy/numpy/random/src/sfc64/LICENSE.md gist URL ID
        "f1f7821f07cf76504a97f6537c818083",
    }
)


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    masked_match: str

    def format(self) -> str:
        return f"{self.path}:{self.line} [{self.rule}] {self.masked_match}"


def mask_match(value: str) -> str:
    """Return a heavily masked preview so CI logs never echo a real secret."""
    if len(value) <= 6:
        return "***"
    return f"{value[:6]}... (len={len(value)})"


def should_scan_path(rel_path: str) -> bool:
    posix = rel_path.replace("\\", "/")
    name_lower = Path(posix).name.lower()
    if name_lower in ALWAYS_SCAN_FILENAMES or name_lower.startswith(".env."):
        return True
    suffix = Path(posix).suffix.lower()
    return suffix in TEXT_EXTENSIONS


def scan_text(
    text: str,
    rel_path: str,
    *,
    check_bare_hex: bool = True,
    allow_hex: frozenset[str] = KNOWN_PUBLIC_HEX,
) -> list[Finding]:
    """Scan a single text buffer and return masked findings."""
    findings: list[Finding] = []
    lines = text.splitlines()

    for line_no, line_text in enumerate(lines, start=1):
        if ALLOW_MARKER_RE.search(line_text):
            continue

        for label, rx in STRONG_PATTERNS:
            for match in rx.finditer(line_text):
                findings.append(
                    Finding(
                        path=rel_path,
                        line=line_no,
                        rule=label,
                        masked_match=mask_match(match.group(0)),
                    )
                )

        if check_bare_hex:
            for match in BARE_HEX_PATTERN.finditer(line_text):
                val = match.group(0)
                if val.lower() in allow_hex:
                    continue
                findings.append(
                    Finding(
                        path=rel_path,
                        line=line_no,
                        rule="Bare Hex 32-128 chars (possible AmiVoice APPKEY / unapproved hash)",
                        masked_match=mask_match(val),
                    )
                )

    return findings


def list_tracked_files(repo_path: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo_path), "ls-files"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def scan_repository(
    repo_path: Path,
    *,
    include_tests: bool = False,
    extra_allow_hex: frozenset[str] = frozenset(),
) -> list[Finding]:
    allow_hex = KNOWN_PUBLIC_HEX | frozenset(h.lower() for h in extra_allow_hex)
    findings: list[Finding] = []

    for rel in list_tracked_files(repo_path):
        posix = rel.replace("\\", "/")
        if not include_tests and posix.startswith("tests/"):
            continue
        if not should_scan_path(posix):
            continue

        file_path = repo_path / rel
        if not file_path.is_file():
            continue

        raw = file_path.read_bytes()
        if b"\x00" in raw[:4096]:
            continue
        text = raw.decode("utf-8", errors="ignore")

        findings.extend(
            scan_text(
                text,
                posix,
                check_bare_hex=True,
                allow_hex=allow_hex,
            )
        )

    return findings


def build_parser() -> argparse.ArgumentParser:
    default_repo = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Scan tracked repository files for hardcoded secrets or bare-hex API keys."
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=default_repo,
        help=f"Git repository root to scan (default: {default_repo})",
    )
    parser.add_argument(
        "--include-tests",
        action="store_true",
        help="Also scan files under tests/ (may flag intentional dummy fixtures).",
    )
    parser.add_argument(
        "--allow-hex",
        action="append",
        default=[],
        help="Additional lowercase/uppercase public hex string to allowlist (repeatable).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    repo_path = args.repo.resolve()

    if not repo_path.is_dir():
        print(f"ERROR: Repository directory not found: {repo_path}", file=sys.stderr)
        return 2

    try:
        findings = scan_repository(
            repo_path,
            include_tests=args.include_tests,
            extra_allow_hex=frozenset(args.allow_hex),
        )
    except (subprocess.CalledProcessError, OSError) as exc:
        print(f"ERROR: Failed to list tracked files via git: {exc}", file=sys.stderr)
        return 2

    if not findings:
        print(f"OK: No potential secrets found in {repo_path.name}.")
        return 0

    print(
        f"FAIL: Found {len(findings)} potential secret(s) in {repo_path.name}:",
        file=sys.stderr,
    )
    for finding in findings:
        print(f"  - {finding.format()}", file=sys.stderr)
    print(
        "Review each hit. If a match is a public checksum/fixture, add it to "
        "KNOWN_PUBLIC_HEX in tools/check_secrets.py or mark the line with "
        "'check-secrets: allow'.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
