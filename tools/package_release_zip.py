"""Package the PyInstaller dist/MeSA output into a release ZIP and SHA-256 file."""

from __future__ import annotations

import argparse
import hashlib
import os
import pathlib
import sys
import zipfile


def load_app_version(repo_root: pathlib.Path) -> str:
    sys.path.insert(0, str(repo_root))
    import version  # noqa: E402

    app_ver = getattr(version, "APP_VERSION", "").strip()
    if not app_ver:
        raise RuntimeError("version.APP_VERSION is empty")
    return app_ver


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--expected-tag",
        default="",
        help="Optional Git tag (e.g. v2.1.1-beta.1) that must match v<APP_VERSION>.",
    )
    parser.add_argument(
        "--out-dir",
        default="release_assets",
        help="Output directory for generated .zip and .sha256 files.",
    )
    args = parser.parse_args()

    repo_root = pathlib.Path(__file__).resolve().parent.parent
    app_ver = load_app_version(repo_root)

    if args.expected_tag and args.expected_tag != f"v{app_ver}":
        print(
            f"ERROR: Tag '{args.expected_tag}' does not match version.py APP_VERSION ('v{app_ver}').",
            file=sys.stderr,
        )
        return 1

    dist_mesa = repo_root / "dist" / "MeSA"
    exe_path = dist_mesa / "MeSA.exe"
    if not exe_path.is_file():
        print(f"ERROR: Expected build artifact not found: {exe_path}", file=sys.stderr)
        return 1

    out_dir = (repo_root / args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    zip_name = f"MeSA-v{app_ver}-win64.zip"
    zip_path = out_dir / zip_name
    sha_path = out_dir / f"{zip_name}.sha256"

    files = sorted(p for p in dist_mesa.rglob("*") if p.is_file())
    if not files:
        print(f"ERROR: No files found inside {dist_mesa}", file=sys.stderr)
        return 1

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in files:
            arcname = (pathlib.Path("MeSA") / file_path.relative_to(dist_mesa)).as_posix()
            zf.write(file_path, arcname=arcname)

    with zipfile.ZipFile(zip_path, "r") as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            print(f"ERROR: Corrupt ZIP entry detected: {bad_member}", file=sys.stderr)
            return 1
        entry_count = len(zf.namelist())

    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest().lower()
    sha_line = f"{digest}  {zip_name}\n"
    sha_path.write_text(sha_line, encoding="utf-8", newline="\n")

    size_bytes = zip_path.stat().st_size
    print(f"Packaged: {zip_path} ({size_bytes:,} bytes, {entry_count} entries)")
    print(f"SHA-256 : {sha_path} -> {sha_line.strip()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
