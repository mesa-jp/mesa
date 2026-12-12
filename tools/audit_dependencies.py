"""
Audit script for installed packages, licenses, dependencies, and bundled binaries
in Python 3.14.8 environment.
Uses only Python standard library (importlib.metadata, os, sys, pathlib).
"""

import sys
import importlib.metadata as md
from pathlib import Path

print(f"Python executable: {sys.executable}")
print(f"Python version: {sys.version}\n")

packages = []
for dist in sorted(md.distributions(), key=lambda d: d.metadata['Name'].lower()):
    meta = dist.metadata
    name = meta['Name']
    ver = meta['Version']
    lic = meta.get('License') or meta.get('License-Expression') or ''
    classifiers = [c for c in meta.get_all('Classifier') or [] if 'License' in c]
    
    # Try locating license file if present
    license_files = []
    binary_files = []
    if dist.files:
        for f in dist.files:
            fname = f.name.lower()
            if any(k in fname for k in ['license', 'copying', 'notice']):
                license_files.append(str(f))
            if any(fname.endswith(ext) for ext in ['.dll', '.pyd', '.ttf', '.otf', '.so']):
                binary_files.append(str(f))
                
    packages.append({
        'name': name,
        'version': ver,
        'license_raw': lic.strip().replace('\n', ' ')[:60],
        'classifiers': classifiers,
        'license_files': license_files,
        'binary_files': binary_files,
        'requires': dist.requires or []
    })

print(f"=== Installed Packages Count: {len(packages)} ===")
for p in packages:
    c_str = p['classifiers'][0].split('::')[-1].strip() if p['classifiers'] else 'No classifier'
    lic = p['license_raw'] or c_str
    print(f"{p['name']:<28} {p['version']:<12} {lic:<30} Binaries: {len(p['binary_files'])}")
