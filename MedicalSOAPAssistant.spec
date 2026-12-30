# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec file for MeSA (Medical SOAP Assistant)
# IMPORTANT: No secret information (API keys, credentials, patient data) is embedded in this EXE.

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[
        ('lib/libogg.dll', 'lib'),
        ('lib/opus.dll', 'lib'),
        ('lib/opusenc.dll', 'lib'),
    ],
    datas=[
        ('mesa_icon.ico', '.'),
        ('mesa_icon.png', '.'),
        ('model_catalog.json', '.'),
        ('docs/USER_TERMS_AND_DISCLAIMER.md', 'docs'),
        ('LICENSE.txt', '.'),
        ('THIRD_PARTY_NOTICES.md', '.'),
        ('licenses', 'licenses'),
    ],
    hiddenimports=[
        'customtkinter',
        'truststore',
        'keyring.backends.Windows',
        'cryptography.hazmat.primitives.ciphers.aead',
        'google.genai',
        'pydantic',
        'providers',
        'providers.base',
        'providers.credentials',
        'providers.gemini_provider',
        'providers.two_stage',
        'providers.amivoice_stt',
        'providers.bedrock_llm',
        'providers.timestamp_mapper',
        'text_edit_helper',
        'session_soap_cache',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Exclude unnecessary modules to minimize EXE size
        # 'tkinter' required by CustomTkinter
        'unittest',
        'test',
        # Exclude build-time setuptools / pkg_resources (cffi C-compiler shims unused by sounddevice dlopen ABI mode)
        'setuptools',
        '_distutils_hack',
        'pkg_resources',
        # Exclude GPL-only modules to prevent GPL copyleft contagion
    ],
    noarchive=False,
)

# Explicitly filter out GPL-only native binaries and data files
# a.binaries filtered
# a.datas filtered

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='MeSA',
    icon='mesa_icon.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # No console window for the GUI app
    disable_windowed_traceback=False,
    argv_emulation=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='MeSA',
)
