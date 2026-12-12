# Third-Party Software Notices and Licenses (MeSA)

**Product**: MeSA (Medical SOAP Assistant)  
**Target Version**: 2.1.0-beta.1  
**License Audit Baseline**: 2026-11-08 (Updated: 2026-11-22 for `packaging` 26.3 runtime notice alignment & `setuptools` bundle exclusion)

This document contains licensing information, copyright attributions, and statutory notices for third-party software, libraries, native binaries, and font assets bundled with, statically or dynamically linked into, or embedded within the MeSA desktop application and its distributed onedir runtime package.

All verbatim primary license files and the official source archive for MPL-2.0 covered components are preserved locally within the application distribution under the `licenses/` directory.

---

## Table of Contents

1. [Ogg Opus Audio Pipeline Native DLLs](#1-ogg-opus-audio-pipeline-native-dlls)
2. [Audio Input and PortAudio Runtime](#2-audio-input-and-portaudio-runtime)
3. [NumPy and Bundled Numerical Libraries (OpenBLAS / LAPACK / GCC Runtime)](#3-numpy-and-bundled-numerical-libraries)
4. [CustomTkinter GUI Framework and Typography](#4-customtkinter-gui-framework-and-typography)
5. [Tcl/Tk 9.0 Windowing Runtime](#5-tcltk-90-windowing-runtime)
6. [Google GenAI SDK, Google Auth, and Requests](#6-google-genai-sdk-google-auth-and-requests)
7. [certifi (Mozilla Public License 2.0) and Source Archive Availability](#7-certifi-mpl-20-and-source-archive-availability)
8. [Core Security, Validation, and Network Utilities](#8-core-security-validation-and-network-utilities)
9. [PyInstaller Bootloader and Runtime Modules](#9-pyinstaller-bootloader-and-runtime-modules)
10. [CPython Standard Runtime, Bundled OpenSSL, and Expat](#10-cpython-standard-runtime-bundled-openssl-and-expat)
11. [Index of Local License Files and Source Archives](#11-index-of-local-license-files-and-source-archives)

---

## 1. Ogg Opus Audio Pipeline Native DLLs

MeSA utilizes three permissive, open-source native dynamic-link libraries (DLLs) on Windows x64 to perform fast, secure in-memory compression of recorded PCM audio into the Ogg Opus format (`audio/ogg`) prior to transmission to AI backends (Gemini / Vertex AI).

### Summary of Included Binaries

| Binary File Name | Primary Upstream Project | License | File Size (Bytes) | SHA-256 Checksum |
| :--- | :--- | :---: | :---: | :--- |
| **`libogg.dll`** | Xiph.Org Foundation (libogg) | **BSD-3-Clause** | 110,080 | `e157ee7a407de44722f5fc95c3ad21f6d8ba4512cc4c4cb19b5d4ee280c30116` |
| **`opus.dll`** | Xiph.Org Foundation / IETF (libopus) | **BSD-3-Clause** | 491,520 | `5fa25b62f72f880acf420120d8ca32d31997620cadaab26ae798d13355012d1b` |
| **`opusenc.dll`** | Xiph.Org Foundation / Jean-Marc Valin (libopusenc) | **BSD-3-Clause** | 186,368 | `f0ef22a144fbdc71b0565a01015c721d0ef41c276bee43bbf0157401427a9d7a` |

- **Acquisition Source**: Official PyPI distribution wheel for PyOgg:
  - Archive Name: `PyOgg-0.6.14a1-py2.py3-none-win_amd64.whl`
  - Distribution URL: `https://files.pythonhosted.org/packages/52/14/34b6b82684f26e517f6947d9c1d43e64dbf1630954f284ffd9912f4c46c8/PyOgg-0.6.14a1-py2.py3-none-win_amd64.whl`
  - Archive SHA-256: `40f79b288b3a667309890885f4cf53371163b7dae17eb17567fb24ab467eca26`
- **Independence from PyOgg Runtime**: MeSA does not install or depend upon the `pyogg` Python package at runtime; it calls the DLLs via `ctypes` (`opus_encoder.py`).

### (1) Ogg License (`libogg.dll`)
```text
Copyright (c) 2002, Xiph.org Foundation

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:

- Redistributions of source code must retain the above copyright
  notice, this list of conditions and the following disclaimer.

- Redistributions in binary form must reproduce the above copyright
  notice, this list of conditions and the following disclaimer in the
  documentation and/or other materials provided with the distribution.

- Neither the name of the Xiph.org Foundation nor the names of its
  contributors may be used to endorse or promote products derived from
  this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
``AS IS'' AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE FOUNDATION
OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### (2) Opus License (`opus.dll`)
```text
Copyright 2001-2011 Xiph.Org, Skype Limited, Octasic,
                    Jean-Marc Valin, Timothy B. Terriberry,
                    CSIRO, Gregory Maxwell, Mark Borgerding,
                    Erik de Castro Lopo

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:

- Redistributions of source code must retain the above copyright
  notice, this list of conditions and the following disclaimer.

- Redistributions in binary form must reproduce the above copyright
  notice, this list of conditions and the following disclaimer in the
  documentation and/or other materials provided with the distribution.

- Neither the name of Internet Society, IETF or IETF Trust, nor the
  names of specific contributors, may be used to endorse or promote
  products derived from this software without specific prior written
  permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
``AS IS'' AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER
OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL,
EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO,
PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR
PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING
NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

Opus is subject to the royalty-free patent licenses which are
specified at:
Xiph.Org Foundation: https://datatracker.ietf.org/ipr/1524/
Microsoft Corporation: https://datatracker.ietf.org/ipr/1914/
Broadcom Corporation: https://datatracker.ietf.org/ipr/1526/
```

### (3) Opusenc License (`opusenc.dll`)
```text
Copyright (c) 1994-2013 Xiph.Org Foundation and contributors
Copyright (c) 2017 Jean-Marc Valin

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:

- Redistributions of source code must retain the above copyright
  notice, this list of conditions and the following disclaimer.

- Redistributions in binary form must reproduce the above copyright
  notice, this list of conditions and the following disclaimer in the
  documentation and/or other materials provided with the distribution.

- Neither the name of the Xiph.Org Foundation nor the names of its
  contributors may be used to endorse or promote products derived from
  this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
``AS IS'' AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE FOUNDATION
OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

---

## 2. Audio Input and PortAudio Runtime

### sounddevice (0.5.6) & libportaudio64bit.dll
MeSA uses `sounddevice` to capture microphone audio and monitor VU meters via WASAPI/MME. The binary package bundles pre-compiled PortAudio binaries.

- **sounddevice License**: MIT License  
  Copyright (c) 2015-2025 Matthias Geier  
  Local License File: [`licenses/third_party/audio/LICENSE-sounddevice.txt`](licenses/third_party/audio/LICENSE-sounddevice.txt)

- **PortAudio (`libportaudio64bit.dll`) License**: MIT-like PortAudio License  
  Copyright (c) 1999-2020 Ross Bencina, Phil Burk, and PortAudio contributors  
  Local License File: [`licenses/third_party/audio/LICENSE-PortAudio.txt`](licenses/third_party/audio/LICENSE-PortAudio.txt)

```text
PortAudio Portable Audio Library
Copyright (c) 1999-2020 Ross Bencina and Phil Burk

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

---

## 3. NumPy and Bundled Numerical Libraries

### NumPy (2.5.4)
NumPy is used for real-time RMS calculation of recorded audio frames. The official Windows x64 wheel (`numpy-2.5.4-cp314-cp314-win_amd64.whl`) bundles native BLAS/LAPACK and GCC runtime libraries in `numpy.libs/` via delvewheel.

All 17 primary upstream license files are preserved in `licenses/third_party/numpy/`.

#### (1) NumPy Core License
- **License**: BSD-3-Clause  
  Copyright (c) 2005-2025, NumPy Developers. All rights reserved.  
  Local File: [`licenses/third_party/numpy/LICENSE.txt`](licenses/third_party/numpy/LICENSE.txt)

#### (2) OpenBLAS (`libscipy_openblas*.dll`)
- **License**: BSD-3-Clause  
  Copyright (c) 2011-2014, The OpenBLAS Project. All rights reserved.  
  Website: `https://github.com/OpenMathLib/OpenBLAS/`

#### (3) LAPACK (`libscipy_openblas*.dll`)
- **License**: BSD-3-Clause-Open-MPI  
  Copyright (c) 1992-2013 The University of Tennessee and The University of Tennessee Research Foundation.  
  Copyright (c) 2000-2013 The University of California Berkeley.  
  Copyright (c) 2006-2013 The University of Colorado Denver. All rights reserved.

#### (4) GCC Runtime Library / libgfortran (`libscipy_openblas*.dll`)
- **License**: **GPL-3.0-or-later WITH GCC-exception-3.1**  
  Copyright (C) 2002-2017 Free Software Foundation, Inc.  
  Website: `https://gcc.gnu.org/git/?p=gcc.git;a=tree;f=libgfortran`

> **Notice Regarding GCC Runtime Library Exception 3.1**:  
> The GCC runtime library (`libgfortran`) statically linked into `libscipy_openblas*.dll` is licensed under the GNU General Public License version 3.0 or later with the **GCC Runtime Library Exception version 3.1**.  
> Under Section 7 of GPLv3 and the Exception terms:  
> *"The purpose of this Exception is to allow compilation of non-GPL (including proprietary) programs to use, in this way, the header files and runtime libraries covered by this Exception."*  
> Accordingly, linking against or bundling `libscipy_openblas*.dll` does not subject NumPy or MeSA to GPL copyleft source disclosure requirements. The full text of GPLv3 and GCC-exception-3.1 is preserved in [`licenses/third_party/numpy/LICENSE.txt`](licenses/third_party/numpy/LICENSE.txt).

#### (5) NumPy Internal Subcomponents
- **libdivide**: zlib License (Copyright (c) 2010-2019 ridiculous_fish, Kim Walisch)
- **pythoncapi-compat**: 0BSD (Copyright Contributors to the pythoncapi_compat project)
- **Google Highway**: Apache-2.0 or BSD-3-Clause (CC0-1.0 for random-inl.h)
- **Dragon4**: MIT License (Copyright (c) 2014 Ryan Juckett)
- **x86-simd-sort**: BSD-3-Clause (Copyright (c) 2022 Intel)
- **SVML**: BSD-3-Clause (Copyright (c) 2005-2021 NumPy Developers)
- **PocketFFT**: BSD-3-Clause (Copyright (c) 2010-2018 Max-Planck-Society)
- **lapack_lite**: BSD-3-Clause (Copyright (c) 1992-2013 Univ of Tennessee, UC Berkeley)
- **numpy.random**: Dual NCSA / BSD-3-Clause (Kevin Sheppard)
  - PCG64 (MIT, Melissa O'Neill) / SFC64 (MIT, Doty-Humphrey) / MT19937 (BSD-3, Roy) / Philox (BSD-3, D.E. Shaw) / SplitMix64 (CC0-1.0, Vigna)

---

## 4. CustomTkinter GUI Framework and Typography

### CustomTkinter (6.0.0)
MeSA's user interface is constructed using CustomTkinter.

- **License Terms & Packaging Observation**:  
  Author: Tom Schimansky (`https://customtkinter.tomschimansky.com`)  
  - Official Wheel Bundled License (`licenses/LICENSE`): **MIT License** (`Copyright (c) 2023 Tom Schimansky`)  
  - PyPI Packaging Metadata (`METADATA`): Declares `License: CC0 1.0 Universal`  
  - PyPI Classifiers: Lists `License :: OSI Approved :: MIT License`  
  The verbatim MIT License text and copyright notice included within the official distribution wheel are reproduced below. The discrepancy with the package metadata declaration (`CC0-1.0`) is recorded here for factual completeness.  
  Local License File: [`licenses/third_party/customtkinter/LICENSE-MIT.txt`](licenses/third_party/customtkinter/LICENSE-MIT.txt)

```text
MIT License

Copyright (c) 2023 Tom Schimansky

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### Font Assets Bundled with CustomTkinter
- **Roboto Fonts (`Roboto-Regular.ttf`, `Roboto-Medium.ttf`)**:  
  License: **Apache License, Version 2.0**  
  Copyright: Copyright 2011 Google Inc. All Rights Reserved.  
  Local License File: [`licenses/third_party/customtkinter/Roboto/LICENSE-Apache-2.0.txt`](licenses/third_party/customtkinter/Roboto/LICENSE-Apache-2.0.txt)

- **CustomTkinter Shapes Font (`CustomTkinter_shapes_font.otf`)**:  
  License: **CC0-1.0 Universal (Public Domain Dedication)**  
  Author: Tom Schimansky

---

## 5. Tcl/Tk 9.0 Windowing Runtime

### Tcl/Tk (9.0.4)
The underlying windowing toolkit utilized by Tkinter in Python 3.14 on Windows is Tcl/Tk 9.0 (`tcl90.dll`, `tcl9tk90.dll`, `_tkinter.pyd`).

- **License**: Tcl/Tk License (BSD-like)  
  Copyright (c) 1987-1994 The Regents of the University of California.  
  Copyright (c) 1994-1998 Sun Microsystems, Inc.  
  Copyright (c) 1998-1999 Scriptics Corporation.  
  Copyright (c) 2002 ActiveState Corporation and other parties.  
  Local License File: [`licenses/third_party/tcl-tk/license.terms`](licenses/third_party/tcl-tk/license.terms)

```text
This software is copyrighted by the Regents of the University of
California, Sun Microsystems, Inc., Scriptics Corporation, ActiveState
Corporation and other parties. The following terms apply to all files
associated with the software unless explicitly disclaimed in
individual files.

The authors hereby grant permission to use, copy, modify, distribute,
and license this software and its documentation for any purpose, provided
that existing copyright notices are retained in all copies and that this
notice is included verbatim in any distributions. No written agreement,
license, or royalty fee is required for any of the authorized uses.
Modifications to this software may be copyrighted by their authors
and need not follow the licensing terms described here, provided that
the new terms are clearly indicated on the first page of each file where
they apply.

IN NO EVENT SHALL THE AUTHORS OR DISTRIBUTORS BE LIABLE TO ANY PARTY
FOR DIRECT, INDIRECT, SPECIAL, INCIDENTAL, OR CONSEQUENTIAL DAMAGES
ARISING OUT OF THE USE OF THIS SOFTWARE, ITS DOCUMENTATION, OR ANY
DERIVATIVES THEREOF, EVEN IF THE AUTHORS HAVE BEEN ADVISED OF THE
POSSIBILITY OF SUCH DAMAGE.

THE AUTHORS AND DISTRIBUTORS SPECIFICALLY DISCLAIM ANY WARRANTIES,
INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE, AND NON-INFRINGEMENT. THIS SOFTWARE
IS PROVIDED ON AN "AS IS" BASIS, AND THE AUTHORS AND DISTRIBUTORS HAVE
NO OBLIGATION TO PROVIDE MAINTENANCE, SUPPORT, UPDATES, ENHANCEMENTS, OR
MODIFICATIONS.
```

---

## 6. Google GenAI SDK, Google Auth, and Requests

### (1) google-genai (2.31.0) & google-auth (2.62.0)
The official Google GenAI SDK and authentication runtime used to communicate with Gemini and Vertex AI endpoints.

- **License**: **Apache License, Version 2.0**  
  Copyright: Copyright Google LLC  
  Local License Files:  
  [`licenses/third_party/google/LICENSE-google-genai.txt`](licenses/third_party/google/LICENSE-google-genai.txt)  
  [`licenses/third_party/google/LICENSE-google-auth.txt`](licenses/third_party/google/LICENSE-google-auth.txt)

### (2) Requests (2.34.2)
- **License**: **Apache License, Version 2.0**  
  Copyright: Copyright 2019 Kenneth Reitz  
  Local License File: [`licenses/third_party/requests/LICENSE-requests.txt`](licenses/third_party/requests/LICENSE-requests.txt)

#### Statutory NOTICE for Requests:
```text
Requests
Copyright 2019 Kenneth Reitz
```

---

## 7. certifi (MPL-2.0) and Source Archive Availability

### certifi (2026.7.22)
`certifi` provides Mozilla's root CA bundle (`cacert.pem`) for validating TLS connections to Google API endpoints.

- **Component**: `certifi`
- **Version**: `2026.7.22`
- **License**: **Mozilla Public License Version 2.0 (MPL-2.0)**  
  - Package Upstream Notice (`certifi` bundle header): [`licenses/third_party/certifi/MPL-2.0.txt`](licenses/third_party/certifi/MPL-2.0.txt)  
  - Official MPL-2.0 Full License Text (Mozilla): [`licenses/third_party/certifi/LICENSE-MPL-2.0-FULL.txt`](licenses/third_party/certifi/LICENSE-MPL-2.0-FULL.txt)

### Source Code Availability Notice (MPL-2.0 Section 3.2):
In accordance with Section 3.2 of the Mozilla Public License 2.0, recipients of the executable distribution are hereby informed that the complete, unmodified Source Code Form of `certifi` version 2026.7.22 is available through the following means:

1. **Upstream Project Repository**:  
   `https://github.com/certifi/python-certifi`  
   Release: `https://pypi.org/project/certifi/2026.7.22/`
2. **Bundled Source Archive (MeSA Local Long-term Preservation)**:  
   For long-term reproducibility and offline availability, an exact, pristine copy of the official Source Distribution (`certifi-2026.7.22.tar.gz`) is included directly within this distribution at:  
   `licenses/source/certifi-2026.7.22.tar.gz`
3. **Cryptographic Integrity Verification**:  
   - Source Archive SHA-256: `741e2c3b351ddf169a738da9f2c048608ff7f2c5cc02f1ebc6b118bb090d5d55`  
   - Verification Record: [`licenses/source/certifi-2026.7.22.tar.gz.sha256`](licenses/source/certifi-2026.7.22.tar.gz.sha256)

> **Notice on MeSA Application Licensing (MPL-2.0 Section 3.3 Larger Work)**:  
> MeSA is a "Larger Work" that combines independent, unmodified modules. In accordance with Section 3.3 of the MPL-2.0, the requirements of MPL-2.0 apply exclusively to `certifi` itself and do not extend to MeSA's proprietary application code or other independent libraries, which remain governed by their respective licenses (e.g., MeSA MIT License).

---

## 8. Core Security, Validation, and Network Utilities

The following permissive open-source libraries are bundled within the distribution package. Verbatim license texts for each component are preserved in `licenses/third_party/packages/`:

| Component | Version | License | Primary Author / Copyright Holder | Local File |
|---|---|---|---|---|
| **keyring** | 25.7.0 | **MIT** | Jason R. Coombs, Kang Zhang | `LICENSE-keyring.txt` |
| **truststore** | 0.10.5 | **MIT** | Seth Michael Larson | `LICENSE-truststore.txt` |
| **pydantic** | 2.14.1 | **MIT** | Samuel Colvin, Pydantic Services Inc. | `LICENSE-pydantic.txt` |
| **pydantic_core** | 2.50.1 | **MIT** | Samuel Colvin, Pydantic Services Inc. | `LICENSE-pydantic_core.txt` |
| **Pillow** | 11.3.0 | **HPND / MIT-CMU (Composite)** | Secret Labs AB, Fredrik Lundh, Jeffrey A. Clark | `licenses/third_party/pillow/LICENSE-pillow.txt` |
| **urllib3** | 2.8.0 | **MIT** | Andrey Petrov and contributors | `LICENSE-urllib3.txt` |
| **httpx** | 0.28.1 | **BSD-3-Clause** | Encode OSS Ltd (Tom Christie) | `LICENSE-httpx.txt` |
| **httpcore** | 1.0.9 | **BSD-3-Clause** | Encode OSS Ltd (Tom Christie) | `LICENSE-httpcore.txt` |
| **h11** | 0.16.0 | **MIT** | Nathaniel J. Smith | `LICENSE-h11.txt` |
| **anyio** | 4.15.1 | **MIT** | Alex Grönholm | `LICENSE-anyio.txt` |
| **sniffio** | 1.3.1 | **MIT OR Apache-2.0** | Nathaniel J. Smith | `LICENSE-sniffio.txt` |
| **idna** | 3.20 | **BSD-3-Clause** | Kim Davies | `LICENSE-idna.txt` |
| **charset-normalizer** | 3.5.2 | **MIT** | Ahmed TAHRI | `LICENSE-charset_normalizer.txt` |
| **darkdetect** | 0.8.0 | **BSD-3-Clause** | Alberto Sottile | `LICENSE-darkdetect.txt` |
| **cffi** | 2.1.1 | **MIT** | Armin Rigo, Maciej Fijalkowski | `LICENSE-cffi.txt` |
| **pycparser** | 3.11 | **BSD-3-Clause** | Eli Bendersky | `LICENSE-pycparser.txt` |
| **typing_extensions** | 4.16.0 | **PSF-2.0** | Python Software Foundation | `LICENSE-typing_extensions.txt` |
| **annotated-types** | 0.8.0 | **MIT** | The annotated-types contributors | `LICENSE-annotated_types.txt` |
| **typing-inspection** | 0.4.4 | **MIT** | Pydantic Services Inc. | `LICENSE-typing_inspection.txt` |
| **distro** | 1.9.0 | **Apache-2.0** | Nir Cohen | `LICENSE-distro.txt` |
| **tenacity** | 9.1.4 | **Apache-2.0** | Julien Danjou | `LICENSE-tenacity.txt` |
| **cryptography** | 50.0.2 | **Apache-2.0 OR BSD-3-Clause** | The Cryptography Developers | `LICENSE-cryptography-APACHE.txt`, `LICENSE-cryptography-BSD.txt` |
| **OpenSSL (in cryptography)** | 4.0.3 | **Apache-2.0** | The OpenSSL Project Authors | `LICENSE-OpenSSL-4.0.3.txt` |
| **pyasn1** | 0.6.4 | **BSD-2-Clause** | Ilya Etingof | `LICENSE-pyasn1.txt` |
| **pyasn1_modules** | 0.4.2 | **BSD-2-Clause** | Ilya Etingof | `LICENSE-pyasn1_modules.txt` |
| **pywin32-ctypes** | 0.2.3 | **BSD-3-Clause** | Matthieu Gautier | `LICENSE-pywin32_ctypes.txt` |
| **websockets** | 16.1.1 | **BSD-3-Clause** | Aymeric Augustin | `LICENSE-websockets.txt` |
| **more-itertools** | 11.2.1 | **MIT** | Erik Rose | `LICENSE-more_itertools.txt` |
| **jaraco.classes** | 3.4.0 | **MIT** | Jason R. Coombs | `LICENSE-jaraco.classes.txt` |
| **jaraco.context** | 6.1.2 | **MIT** | Jason R. Coombs | `LICENSE-jaraco.context.txt` |
| **jaraco.functools** | 4.6.0 | **MIT** | Jason R. Coombs | `LICENSE-jaraco.functools.txt` |
| **packaging** | 26.3 | **Apache-2.0 OR BSD-2-Clause** | Donald Stufft and individual contributors | `LICENSE-packaging.txt`, `LICENSE-packaging-APACHE.txt`, `LICENSE-packaging-BSD.txt` |

### Special Packaging Notes for Core Utilities

#### (1) Pillow (11.3.0) & Statically Linked Imaging Libraries
- **Pillow Core License**: **HPND / MIT-CMU License** (Historical Permission Notice and Disclaimer).  
  Copyright (c) 1997-2011 by Secret Labs AB; Copyright (c) 1995-2011 by Fredrik Lundh and contributors; Copyright (c) 2010 by Jeffrey A. Clark and contributors.
- **Embedded Static Libraries**: The official PyPI Windows x64 binary wheel (`pillow-11.3.0-cp314-win_amd64.whl`) compiles and statically links the following third-party libraries into its C-extension modules (`.pyd`), requiring no external DLLs:
  - **FreeType 2.13.3**: FreeType Project (FTL / GPLv2)
  - **LittleCMS 2.17**: Marti Maria Saguer (MIT License)
  - **libwebp 1.5.0**: Google Inc. (BSD-3-Clause)
  - **libavif 1.3.0**: Joe Drago, Alliance for Open Media (BSD-2-Clause)
  - **libjpeg-turbo 3.1.1**: D. R. Commander, IJG (IJG / Modified BSD-3-Clause / zlib)
  - **OpenJPEG 2.5.3**: Universite catholique de Louvain, CNES (BSD-2-Clause)
  - **zlib-ng 2.2.4 (1.3.1.zlib-ng)**: Jean-loup Gailly, Mark Adler, Hans Kristian Rosbach (zlib License)
  - **libtiff 4.7.0**: Sam Leffler, Silicon Graphics Inc. (libtiff BSD-like)
  - **Brotli**: Brotli Authors (MIT License)
  - **libyuv**: The LibYuv Project Authors (BSD-3-Clause)
- **Verbatim License Texts**: Verbatim licenses and statutory notices for all above statically linked libraries are preserved in the official composite license file: [`licenses/third_party/pillow/LICENSE-pillow.txt`](licenses/third_party/pillow/LICENSE-pillow.txt).
- **GPL Exclusion Verification**: Runtime feature introspection (`Image.core.HAVE_LIBIMAGEQUANT == False`, `PIL.features.check_feature('libimagequant') == False`, `PIL.features.pilinfo()`) confirms that the GPLv3-licensed library `libimagequant` is **not** compiled or included in this binary distribution.

#### (2) cryptography (50.0.2) & Statically Linked OpenSSL (4.0.3)
- **cryptography Core License**: **Apache License, Version 2.0 OR BSD-3-Clause** (Dual-licensed upstream at licensee's choice).  
  Copyright (c) Individual contributors. All rights reserved.  
  - Local License Files: [`licenses/third_party/packages/LICENSE-cryptography-APACHE.txt`](licenses/third_party/packages/LICENSE-cryptography-APACHE.txt), [`licenses/third_party/packages/LICENSE-cryptography-BSD.txt`](licenses/third_party/packages/LICENSE-cryptography-BSD.txt), and pointer file [`licenses/third_party/packages/LICENSE-cryptography.txt`](licenses/third_party/packages/LICENSE-cryptography.txt).
- **Embedded OpenSSL 4.0.3**: The official Windows x64 binary wheel (`cryptography-50.0.2-cp311-abi3-win_amd64.whl`) statically compiles and embeds **OpenSSL 4.0.3** directly into `cryptography/hazmat/bindings/_rust.pyd` (verified via `sboms/sbom.json`: `"build:flags": "no-zlib no-shared..."` and `backend.openssl_version_text()`):
  - **Component**: OpenSSL 4.0.3 (Statically linked into cryptography `_rust.pyd`)
  - **License**: **Apache License, Version 2.0** (Verbatim text in official `LICENSE.txt`)
  - **Copyright**:
    - `Copyright (c) 1998-2026 The OpenSSL Project Authors. All rights reserved.`
    - `Copyright (c) 1995-1998 Eric A. Young, Tim J. Hudson. All rights reserved.`
  - **Local License File**: [`licenses/third_party/packages/LICENSE-OpenSSL-4.0.3.txt`](licenses/third_party/packages/LICENSE-OpenSSL-4.0.3.txt) (Official unmodified Apache-2.0 `LICENSE.txt`, 10,175 B, SHA-256: `7d5450cb2d142651b8afa315b5f238efc805dad827d91ba367d8516bc9d49e7a`)
  - **Distinction from CPython OpenSSL**: This embedded static OpenSSL 4.0.3 is completely separate from CPython's bundled dynamic OpenSSL 3.5.9 DLLs (`libcrypto-3.dll`, `libssl-3.dll`).

---

## 9. PyInstaller Bootloader and Runtime Modules

### (1) PyInstaller Bootloader (`MeSA.exe` Core)
- **License**: **GNU General Public License v2.0 or later WITH Bootloader Exception**  
  Copyright (c) 2010-2023, PyInstaller Development Team.  
  Copyright (c) 2005-2009, Giovanni Bajo.  
  Local License File: [`licenses/third_party/pyinstaller/COPYING-PyInstaller-6.22.3.txt`](licenses/third_party/pyinstaller/COPYING-PyInstaller-6.22.3.txt)

```text
Bootloader Exception:
In addition to the permissions in the GNU General Public License, the
authors give you unlimited permission to link or embed compiled bootloader
and related files into combinations with other programs, and to distribute
those combinations without any restriction coming from the use of those
files. (The General Public License restrictions do apply in other respects;
for example, they cover modification of the files, and distribution when
not linked into a combined executable.)
```

### (2) PyInstaller Run-time Hooks and Support Modules
- **License**: **Apache License, Version 2.0**  
  Copyright (c) 2005-2023, PyInstaller Development Team.  
  Runtime modules embedded into the executable package (`_pyi_rth_utils`, etc.) are licensed under Apache-2.0 as stated in `COPYING.txt`.

---

## 10. CPython Standard Runtime, Bundled OpenSSL, and Expat

The distributed onedir runtime package includes the official CPython 3.14.8 64-bit runtime (`python314.dll`, standard library C-extensions, and runtime dependencies).

### (1) CPython Core (3.14.8)
- **License**: **Python Software Foundation License Version 2 (PSF-2.0)**  
  Copyright (c) 2001-2026 Python Software Foundation. All rights reserved.  
  - Local License File: [`licenses/third_party/python/LICENSE-Python-3.14.8.txt`](licenses/third_party/python/LICENSE-Python-3.14.8.txt)  
  - Scope Note: CPython's root `LICENSE.txt` includes the PSF license, MSVC Distributable Code conditions, bzip2 (1.0.8), libffi, Zstandard, and Tcl/Tk notices, but does not embed the separate license texts for OpenSSL or Expat.

### (2) Bundled OpenSSL Runtime (3.5.9)
- **Binaries**: `libcrypto-3.dll`, `libssl-3.dll` (loaded via `_ssl.pyd` and `_hashlib.pyd`)  
- **Version**: **OpenSSL 3.5.9** (Verified via `ssl.OPENSSL_VERSION`: `OpenSSL 3.5.9 29 Sep 2026`)  
- **License**: **Apache License, Version 2.0** (Verbatim text in official `LICENSE.txt`)  
- **Copyright**:
  - `Copyright (c) 1998-2026 The OpenSSL Project Authors. All rights reserved.`
  - `Copyright (c) 1995-1998 Eric A. Young, Tim J. Hudson. All rights reserved.`
- **Local License File**: [`licenses/third_party/python/LICENSE-OpenSSL-3.5.9.txt`](licenses/third_party/python/LICENSE-OpenSSL-3.5.9.txt) (Official unmodified Apache-2.0 `LICENSE.txt`, 10,175 B, SHA-256: `7d5450cb2d142651b8afa315b5f238efc805dad827d91ba367d8516bc9d49e7a`)  
- **Note**: This dynamic shared library runtime is bundled by CPython Windows installers and is separate from the OpenSSL 4.0.3 statically compiled inside cryptography's `_rust.pyd`.

### (3) Bundled Expat XML Parser (2.8.5)
- **Binary**: `pyexpat.pyd` (and `_elementtree.pyd`)  
- **Version**: **Expat 2.8.5** (Verified via `pyexpat.EXPAT_VERSION`: `expat_2.8.5`)  
- **License**: **MIT License**  
- **Copyright**:
  - `Copyright (c) 1998-2000 Thai Open Source Software Center Ltd and Clark Cooper`
  - `Copyright (c) 2001-2025 Expat maintainers`
- **Local License File**: [`licenses/third_party/python/LICENSE-Expat-2.8.5.txt`](licenses/third_party/python/LICENSE-Expat-2.8.5.txt) (Official unmodified `COPYING`, 1,144 B, SHA-256: `31b15de82aa19a845156169a17a5488bf597e561b2c318d159ed583139b25e87`)

---

## 11. Index of Local License Files and Source Archives

All verbatim license documents and source archives referenced above are organized on disk as follows:

```text
licenses/
├── source/
│   ├── certifi-2026.7.22.tar.gz          # Official unmodified PyPI Source Distribution
│   └── certifi-2026.7.22.tar.gz.sha256   # Cryptographic SHA-256 verification hash
└── third_party/
    ├── audio/
    │   ├── LICENSE-PortAudio.txt          # PortAudio License (libportaudio64bit.dll)
    │   └── LICENSE-sounddevice.txt        # sounddevice MIT License
    ├── certifi/
    │   ├── MPL-2.0.txt                    # certifi Package Upstream License Notice
    │   └── LICENSE-MPL-2.0-FULL.txt       # Mozilla Official MPL-2.0 Full Text
    ├── customtkinter/
    │   ├── LICENSE-MIT.txt                # Tom Schimansky MIT License
    │   ├── METADATA-NOTICE.txt            # CC0 / MIT Packaging Record Notice
    │   └── Roboto/
    │       └── LICENSE-Apache-2.0.txt     # Roboto Font Apache 2.0 License
    ├── google/
    │   ├── LICENSE-google-auth.txt        # google-auth Apache 2.0 License
    │   └── LICENSE-google-genai.txt       # google-genai Apache 2.0 License
    ├── numpy/
    │   ├── LICENSE.txt                    # NumPy, OpenBLAS, LAPACK, GCC-exception-3.1
    │   └── (16 internal subcomponent license files in original hierarchy)
    ├── packages/
    │   ├── LICENSE-anyio.txt
    │   ├── LICENSE-cffi.txt
    │   ├── LICENSE-cryptography.txt       # Upstream license pointer notice
    │   ├── LICENSE-cryptography-APACHE.txt# Cryptography Apache-2.0 License
    │   ├── LICENSE-cryptography-BSD.txt   # Cryptography BSD-3-Clause License
    │   ├── LICENSE-OpenSSL-4.0.3.txt      # OpenSSL 4.0.3 Apache-2.0 (embedded in cryptography)
    │   ├── LICENSE-packaging.txt          # Packaging dual-license selector notice
    │   ├── LICENSE-packaging-APACHE.txt   # Packaging Apache-2.0 License
    │   ├── LICENSE-packaging-BSD.txt      # Packaging BSD-2-Clause License
    │   ├── LICENSE-keyring.txt
    │   ├── LICENSE-pydantic.txt
    │   ├── LICENSE-truststore.txt
    │   ├── LICENSE-urllib3.txt
    │   └── (verbatim license texts for remaining runtime dependencies)
    ├── pillow/
    │   └── LICENSE-pillow.txt             # HPND / MIT-CMU Composite License (all static libs)
    ├── pyinstaller/
    │   └── COPYING-PyInstaller-6.22.3.txt # Bootloader Exception & Apache-2.0 Hooks
    ├── python/
    │   ├── LICENSE-Python-3.14.8.txt      # PSF-2.0 CPython Core License
    │   ├── LICENSE-OpenSSL-3.5.9.txt      # OpenSSL 3.5.9 Apache-2.0 (CPython DLLs)
    │   └── LICENSE-Expat-2.8.5.txt        # Expat 2.8.5 MIT License (pyexpat)
    ├── requests/
    │   ├── LICENSE-requests.txt           # Requests Apache 2.0 License
    │   └── NOTICE-requests.txt            # Kenneth Reitz Statutory NOTICE
    └── tcl-tk/
        └── license.terms                  # Tcl/Tk 9.0.4 License Terms
```
