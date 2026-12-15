"""Generate and validate the CycloneDX v1.6 SBOM for MeSA runtime distributions.

This script takes a CycloneDX JSON generated from a clean runtime-only Python
environment (e.g. via `cyclonedx-py environment .venv_sbom --sv 1.6 --of JSON`),
filters out any build/packaging-only tools (such as PyInstaller or setuptools),
injects the bundled native Opus DLL components (`libogg.dll`, `opus.dll`,
`opusenc.dll`) with live SHA-256 digests, sets the root `MeSA` application
metadata, and validates the resulting SBOM.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.metadata as md
import json
import pathlib
import sys
import uuid


EXCLUDED_PACKAGE_NAMES: frozenset[str] = frozenset(
    {
        "pip",
        "setuptools",
        "wheel",
        "pyinstaller",
        "pyinstaller-hooks-contrib",
        "altgraph",
        "pefile",
        "pywin32-ctypes",
        "cyclonedx-bom",
        "cyclonedx-python-lib",
        "packageurl-python",
        "py-serializable",
        "sortedcontainers",
        "license-expression",
        "boolean-py",
        "defusedxml",
    }
)

NATIVE_DLL_SPECS: tuple[dict[str, str], ...] = (
    {
        "bom_ref": "native-libogg",
        "name": "libogg.dll",
        "rel_path": "lib/libogg.dll",
        "description": "Xiph.Org libogg native runtime DLL (from PyOgg-0.6.14a1-py2.py3-none-win_amd64.whl)",
        "supplier": "Xiph.Org Foundation",
        "license_id": "BSD-3-Clause",
        "purl": "pkg:generic/libogg@1.3.5?arch=x86_64&os=windows",
    },
    {
        "bom_ref": "native-libopus",
        "name": "opus.dll",
        "rel_path": "lib/opus.dll",
        "description": "Xiph.Org / IETF libopus native runtime DLL (from PyOgg-0.6.14a1-py2.py3-none-win_amd64.whl)",
        "supplier": "Xiph.Org Foundation",
        "license_id": "BSD-3-Clause",
        "purl": "pkg:generic/libopus@1.4?arch=x86_64&os=windows",
    },
    {
        "bom_ref": "native-libopusenc",
        "name": "opusenc.dll",
        "rel_path": "lib/opusenc.dll",
        "description": "Xiph.Org libopusenc native runtime DLL (from PyOgg-0.6.14a1-py2.py3-none-win_amd64.whl)",
        "supplier": "Xiph.Org Foundation",
        "license_id": "BSD-3-Clause",
        "purl": "pkg:generic/libopusenc@0.2.1?arch=x86_64&os=windows",
    },
)


def _norm_name(name: str) -> str:
    return name.strip().lower().replace("_", "-")


def _sha256_file(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest().lower()


def load_app_version(repo_root: pathlib.Path) -> str:
    sys.path.insert(0, str(repo_root))
    import version  # noqa: E402

    app_ver = getattr(version, "APP_VERSION", "").strip()
    if not app_ver:
        raise RuntimeError("version.APP_VERSION is empty")
    return app_ver


def build_raw_cdx_from_active_env() -> dict:
    """Fallback builder using stdlib importlib.metadata (for local offline inspection)."""
    components = []
    refs = []
    for dist in sorted(md.distributions(), key=lambda d: (d.metadata.get("Name") or "").lower()):
        name = (dist.metadata.get("Name") or "").strip()
        ver = (dist.metadata.get("Version") or "").strip()
        if not name or not ver:
            continue
        norm = _norm_name(name)
        ref = f"pkg:pypi/{norm}@{ver}"
        comp: dict = {
            "type": "library",
            "bom-ref": ref,
            "name": name,
            "version": ver,
            "purl": ref,
        }
        lic = (dist.metadata.get("License-Expression") or dist.metadata.get("License") or "").strip()
        if lic:
            single_line = " ".join(lic.splitlines())[:120]
            comp["licenses"] = [{"license": {"name": single_line}}]
        components.append(comp)
        refs.append(ref)

    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "components": components,
        "dependencies": [{"ref": r, "dependsOn": []} for r in refs],
    }


def enrich_sbom(
    raw_cdx: dict,
    repo_root: pathlib.Path,
    app_version: str,
    zip_path: pathlib.Path | None = None,
) -> dict:
    """Filter build-only tools, attach native DLLs and MeSA root metadata, and validate."""
    raw_components = raw_cdx.get("components") or []
    raw_dependencies = raw_cdx.get("dependencies") or []

    excluded_refs: set[str] = set()
    kept_components: list[dict] = []
    kept_refs: list[str] = []

    for comp in raw_components:
        cname = _norm_name(comp.get("name", ""))
        cref = comp.get("bom-ref") or comp.get("purl") or cname
        # Drop any pre-existing root/self entry or build-only package
        if cname in EXCLUDED_PACKAGE_NAMES or cname in {"mesa", "mesa-(medical-soap-assistant)"}:
            if cref:
                excluded_refs.add(cref)
            continue
        kept_components.append(comp)
        if cref:
            kept_refs.append(cref)

    # Identify top-level Python refs from raw dependency graph or keep all kept_refs under root
    existing_deps: list[dict] = []
    seen_dep_refs: set[str] = set()
    for dep in raw_dependencies:
        ref = dep.get("ref", "")
        if not ref or ref in excluded_refs:
            continue
        # Only rewrite Python component dependency nodes; ignore raw cyclonedx root node if any
        if ref not in kept_refs:
            continue
        depends_on = [d for d in (dep.get("dependsOn") or []) if d not in excluded_refs and d in kept_refs]
        existing_deps.append({"ref": ref, "dependsOn": depends_on})
        seen_dep_refs.add(ref)

    for ref in kept_refs:
        if ref not in seen_dep_refs:
            existing_deps.append({"ref": ref, "dependsOn": []})

    # Build native DLL components directly from repository lib/ files
    native_components: list[dict] = []
    native_refs: list[str] = []
    for spec in NATIVE_DLL_SPECS:
        dll_path = repo_root / spec["rel_path"]
        if not dll_path.is_file():
            raise FileNotFoundError(f"Required native DLL not found for SBOM: {dll_path}")
        digest = _sha256_file(dll_path)
        native_comp = {
            "type": "library",
            "bom-ref": spec["bom_ref"],
            "name": spec["name"],
            "description": spec["description"],
            "supplier": {"name": spec["supplier"]},
            "purl": spec["purl"],
            "licenses": [{"license": {"id": spec["license_id"]}}],
            "hashes": [{"alg": "SHA-256", "content": digest}],
            "properties": [
                {"name": "mesa:bundle_path", "value": f"_internal/{spec['rel_path']}"},
                {"name": "mesa:file_size_bytes", "value": str(dll_path.stat().st_size)},
            ],
        }
        native_components.append(native_comp)
        native_refs.append(spec["bom_ref"])
        existing_deps.append({"ref": spec["bom_ref"], "dependsOn": []})

    root_ref = f"pkg:github/mesa-jp/mesa@v{app_version}"
    root_component: dict = {
        "type": "application",
        "bom-ref": root_ref,
        "name": "MeSA (Medical SOAP Assistant)",
        "version": app_version,
        "description": "Local Windows client for recording clinical conversations and drafting SOAP notes via Google Gemini API.",
        "licenses": [{"license": {"id": "MIT"}}],
        "externalReferences": [
            {"type": "website", "url": "https://mesa-jp.github.io/"},
            {"type": "vcs", "url": "https://github.com/mesa-jp/mesa"},
        ],
        "properties": [
            {"name": "mesa:target_platform", "value": "Windows x86_64"},
            {"name": "mesa:notices_file", "value": "THIRD_PARTY_NOTICES.md"},
        ],
    }

    if zip_path is not None:
        if not zip_path.is_file():
            raise FileNotFoundError(f"Release ZIP not found for SBOM metadata: {zip_path}")
        root_component["hashes"] = [{"alg": "SHA-256", "content": _sha256_file(zip_path)}]
        root_component["properties"].append({"name": "mesa:release_archive", "value": zip_path.name})

    # Root depends on top-level runtime components + all 3 native DLLs
    root_depends_on = sorted(set(kept_refs) | set(native_refs))
    final_deps = [{"ref": root_ref, "dependsOn": root_depends_on}] + existing_deps

    existing_tools = raw_cdx.get("metadata", {}).get("tools")
    timestamp = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    metadata: dict = {
        "timestamp": timestamp,
        "component": root_component,
    }
    if existing_tools:
        metadata["tools"] = existing_tools
    else:
        metadata["tools"] = {
            "components": [
                {
                    "type": "application",
                    "name": "tools/generate_sbom.py",
                    "version": app_version,
                }
            ]
        }

    sbom = {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": raw_cdx.get("specVersion") or "1.6",
        "serialNumber": raw_cdx.get("serialNumber") or f"urn:uuid:{uuid.uuid4()}",
        "version": int(raw_cdx.get("version") or 1),
        "metadata": metadata,
        "components": kept_components + native_components,
        "dependencies": final_deps,
    }

    validate_sbom(sbom, expected_version=app_version)
    return sbom


def validate_sbom(sbom: dict, expected_version: str) -> None:
    if sbom.get("bomFormat") != "CycloneDX":
        raise ValueError("Invalid bomFormat")
    meta_comp = sbom.get("metadata", {}).get("component", {})
    if meta_comp.get("version") != expected_version:
        raise ValueError(f"SBOM root version mismatch: {meta_comp.get('version')} != {expected_version}")

    comp_names = {_norm_name(c.get("name", "")) for c in sbom.get("components", [])}
    for banned in EXCLUDED_PACKAGE_NAMES:
        if banned in comp_names:
            raise ValueError(f"Build-only package leaked into SBOM: {banned}")

    for required in ("libogg.dll", "opus.dll", "opusenc.dll"):
        if required not in comp_names:
            raise ValueError(f"Required native DLL missing from SBOM: {required}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--raw-cdx",
        default="",
        help="Path to raw CycloneDX JSON produced by cyclonedx-py. If omitted, inspects active Python environment.",
    )
    parser.add_argument(
        "--zip-path",
        default="",
        help="Optional packaged release ZIP path to record its SHA-256 on the root application component.",
    )
    parser.add_argument(
        "--out-file",
        default="",
        help="Output path (defaults to release_assets/MeSA-v<APP_VERSION>-win64.cdx.json).",
    )
    args = parser.parse_args()

    repo_root = pathlib.Path(__file__).resolve().parent.parent
    app_ver = load_app_version(repo_root)

    if args.raw_cdx:
        raw_path = pathlib.Path(args.raw_cdx)
        raw_cdx = json.loads(raw_path.read_text(encoding="utf-8"))
    else:
        raw_cdx = build_raw_cdx_from_active_env()

    zip_path = pathlib.Path(args.zip_path) if args.zip_path else None
    sbom = enrich_sbom(raw_cdx=raw_cdx, repo_root=repo_root, app_version=app_ver, zip_path=zip_path)

    out_path = (
        pathlib.Path(args.out_file)
        if args.out_file
        else repo_root / "release_assets" / f"MeSA-v{app_ver}-win64.cdx.json"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(sbom, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    print(
        f"SBOM generated: {out_path} "
        f"(components={len(sbom['components'])}, spec={sbom['specVersion']}, size={out_path.stat().st_size:,} B)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
