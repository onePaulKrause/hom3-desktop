# Third-party notices

HOM3 is published under the HOM3 Personal Source License 1.0.0 (LICENSE.txt). The
official zip from hom3.org is licensed separately, under the EULA (EULA.txt). Neither
covers the third-party parts below: each keeps its own license, named here, and nothing in
HOM3's licenses changes those terms. HOM3 ships the third-party files unchanged.

Release hom3v7r. Last reviewed 2026-12-22.

1. Voice programs and libraries
2. Voice models
3. Data
4. Python packages
5. Outside services HOM3 can contact
6. License texts

## 1. Voice programs and libraries (firstmate/models)

First Mate's voice runs these as separate programs. HOM3 does not link them into its own
code.

| Part | Files | License | Source |
|---|---|---|---|
| Piper 2023.11.14-2 | piper.exe | MIT | https://github.com/rhasspy/piper, commit 38917ffd8c0e219c6581d73e07b30ef1d572fce1 |
| fmt 10.0.0 and spdlog 1.12.0, inside piper.exe | piper.exe | MIT | https://github.com/fmtlib/fmt, https://github.com/gabime/spdlog |
| JSON for Modern C++, inside piper.exe and piper_phonemize.dll | piper.exe, piper_phonemize.dll | MIT | https://github.com/nlohmann/json |
| UTF8-CPP, inside piper.exe | piper.exe | Boost Software License 1.0 | https://github.com/nemtrif/utfcpp |
| uni-algo, inside piper_phonemize.dll | piper_phonemize.dll | Unlicense (public domain) or MIT | https://github.com/uni-algo/uni-algo |
| piper-phonemize | piper_phonemize.dll | MIT | https://github.com/rhasspy/piper-phonemize, commit ba3cc06c5248215928821f1393b2b854a936991a |
| libtashkeel | libtashkeel_model.ort | MIT | https://github.com/mush42/libtashkeel |
| eSpeak NG, the fork Piper uses | espeak-ng.dll, espeak-ng-data/ | GPL-3.0-or-later | https://github.com/rhasspy/espeak-ng, commit 0f65aa301e0d6bae5e172cc74197d32a6182200f |
| ONNX Runtime 1.14.1 | onnxruntime.dll, onnxruntime_providers_shared.dll | MIT | https://github.com/microsoft/onnxruntime |
| whisper.cpp and ggml | whisper-cli.exe, main.exe, whisper.dll, ggml.dll, ggml-base.dll, ggml-cpu.dll | MIT | https://github.com/ggml-org/whisper.cpp |
| SDL2 2.28.5 | SDL2.dll | zlib | https://github.com/libsdl-org/SDL |

ONNX Runtime contains further third-party code. Microsoft lists it in
https://github.com/microsoft/onnxruntime/blob/v1.14.1/ThirdPartyNotices.txt.

### eSpeak NG (GNU GPL, version 3 or later)

Copyright (C) Jonathan Duddington, Reece H. Dunn and the other eSpeak NG contributors.

eSpeak NG is free software: you can redistribute it and modify it under the terms of the
GNU General Public License as published by the Free Software Foundation, version 3 or
(at your option) any later version. It comes with no warranty. The full license is at the
end of this file.

Its complete source code, at the commit named above, comes with HOM3, with the build file
piper-phonemize used for it. In the official zip both are in the folder third_party_source.
For the git repository they are attached to each release at
https://github.com/onePaulKrause/hom3-desktop/releases. You may replace espeak-ng.dll and
espeak-ng-data/ with your own build.

## 2. Voice models

The official zip holds the Whisper model and may hold the voice too. The git repository
holds only the voice's .json file. HOM3's installer and first page fetch whatever is
missing when you ask for it.

| Part | File | License | Source |
|---|---|---|---|
| Whisper base.en, in ggml format | firstmate/models/whisper/ggml-base.en.bin | MIT | https://huggingface.co/ggerganov/whisper.cpp |
| Piper voice "amy", US English, medium | firstmate/models/piper/voices/en_US-amy-medium.onnx, .onnx.json | Piper voices: MIT. The recordings behind it: see below | https://huggingface.co/rhasspy/piper-voices |

Voice attribution: en_US-amy-medium was trained and published by the Piper project
(Michael Hansen and contributors) on the amy dataset from Mycroft AI's mimic3-voices
(https://github.com/MycroftAI/mimic3-voices), licensed under Creative Commons
Attribution-ShareAlike 4.0 (https://creativecommons.org/licenses/by-sa/4.0/). Its model
card says the training started from Piper's voice "lessac". The recordings behind that voice
(Lessac Technologies, Inc. and Voice Factory International, Inc.) are licensed for research
purposes: https://www.cstr.ed.ac.uk/projects/blizzard/2013/lessac_blizzard2013/license.html.
HOM3 uses the voice unchanged. Settings > VOICE offers others.

## 3. Data

| Part | File | Terms | Source |
|---|---|---|---|
| JPL planetary ephemeris DE440s | app/ephemeris/de440s.bsp | Produced by NASA's Jet Propulsion Laboratory and distributed by NAIF | https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/ |

Credit: R. S. Park, W. M. Folkner, J. G. Williams and D. H. Boggs, "The JPL Planetary and
Lunar Ephemerides DE440 and DE441", The Astronomical Journal 161:105 (2021).

## 4. Python packages (vendored-wheels)

Each wheel carries its license file inside it, and those texts apply. Two do not: pyserial,
whose license is in section 6, and x25519, which says it is in the public domain. The embit
and crcmod wheels were built from the source packages on PyPI, unchanged. The LGPL packages
are unmodified libraries whose source is in their wheels, and you may replace them with your
own builds.

Some wheels bundle C or Rust libraries. The wheels of numpy (OpenBLAS, LAPACK), coincurve
(libsecp256k1), pynacl (libsodium) and httptools (llhttp) carry those notices themselves.
OpenSSL, inside cryptography, is under the Apache License 2.0, whose text is LICENSE.APACHE
in that wheel. libuv, inside uvloop, is under the MIT License (section 6).

| Package | Version | License | Wheels for |
|---|---|---|---|
| annotated-doc | 0.0.4 | MIT | all |
| annotated-types | 0.7.0 | MIT | all |
| anyio | 4.14.0 | MIT | all |
| appdirs | 1.4.4 | MIT | all |
| argon2-cffi | 25.1.0 | MIT | all |
| argon2-cffi-bindings | 25.1.0 | MIT | Windows, Linux |
| bip-utils | 2.12.1 | MIT | all |
| bitarray | 3.8.2 | PSF-2.0 | Windows, Linux |
| cbor2 | 5.9.0 | MIT | Windows, Linux |
| certifi | 2026.11.20 | MPL-2.0 | all |
| cffi | 2.0.0 | MIT | Windows, Linux |
| charset-normalizer | 3.4.7 | MIT | Windows, Linux |
| click | 8.4.1 | BSD-3-Clause | all |
| coincurve | 21.0.0 | MIT or Apache-2.0 | Windows, Linux |
| colorama | 0.4.6 | BSD-3-Clause | all |
| crcmod | 1.7 | MIT | all |
| cryptography | 49.0.0 | Apache-2.0 or BSD-3-Clause | Windows, Linux |
| ecdsa | 0.19.2 | MIT | all |
| ed25519-blake2b-fork | 1.4.2 | MIT | Windows, Linux |
| embit | 0.8.0 | MIT | all |
| eval-type-backport | 0.4.0 | MIT | all |
| fastapi | 0.137.2 | MIT | all |
| gitdb | 4.0.12 | BSD-3-Clause | all |
| GitPython | 3.1.50 | BSD-3-Clause | all |
| h11 | 0.16.0 | MIT | all |
| httpcore | 1.0.9 | BSD-3-Clause | all |
| httptools | 0.8.0 | MIT | Windows, Linux |
| httpx | 0.28.1 | BSD-3-Clause | all |
| idna | 3.18 | BSD-3-Clause | all |
| Jinja2 | 3.1.6 | BSD-3-Clause | all |
| jplephem | 2.24 | MIT | all |
| MarkupSafe | 3.0.3 | BSD-3-Clause | Windows, Linux |
| numpy | 2.4.6 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | Windows, Linux |
| opentimestamps | 0.4.5 | LGPL-3.0-or-later | all |
| opentimestamps-client | 0.7.2 | LGPL-3.0-or-later | all |
| protobuf | 7.35.1 | BSD-3-Clause | Windows, Linux |
| psutil | 7.2.2 | BSD-3-Clause | Windows, Linux |
| py-sr25519-bindings | 0.2.4 | Apache-2.0 | Windows, Linux |
| pycparser | 3.0 | BSD-3-Clause | all |
| pycryptodome | 3.23.0 | BSD-2-Clause, with public domain parts | Windows, Linux |
| pycryptodomex | 3.23.0 | BSD-2-Clause, with public domain parts | Windows, Linux |
| pydantic | 2.13.4 | MIT | all |
| pydantic-core | 2.46.4 | MIT | Windows, Linux |
| PyNaCl | 1.6.2 | Apache-2.0 | Windows, Linux |
| pyserial | 3.5 | BSD-3-Clause (text below) | all |
| PySocks | 1.7.1 | BSD-3-Clause | all |
| python-bitcoinlib | 0.12.2 | LGPL-3.0-or-later | all |
| python-dotenv | 1.2.2 | BSD-3-Clause | all |
| python-multipart | 0.0.32 | Apache-2.0 | all |
| pytoniq-core-fork | 0.1.48 | MIT | all |
| PyYAML | 6.0.3 | MIT | Windows, Linux |
| requests | 2.34.2 | Apache-2.0 | all |
| sgp4 | 2.25 | MIT | Windows, Linux |
| shamir-mnemonic | 0.3.0 | MIT | all |
| six | 1.17.0 | MIT | all |
| skyfield | 1.54 | MIT | all |
| smmap | 5.0.3 | BSD-3-Clause | all |
| starlette | 1.3.1 | BSD-3-Clause | all |
| typing-extensions | 4.15.0 | PSF-2.0 | all |
| typing-inspection | 0.4.2 | MIT | all |
| urllib3 | 2.7.0 | MIT | all |
| uvicorn | 0.49.0 | BSD-3-Clause | all |
| uvloop | 0.22.1 | MIT or Apache-2.0 | Linux |
| watchfiles | 1.2.0 | MIT | Windows, Linux |
| websockets | 16.0 | BSD-3-Clause | Windows, Linux |
| x25519 | 0.0.2 | Public domain, as its metadata says | all |

## 5. Outside services HOM3 can contact

These services are not part of HOM3. Their own terms and privacy policies apply to you.
A new install starts with AIRGAP on: HOM3's server then refuses every connection that is
not to this machine, and nothing below happens until you turn AIRGAP off in the Security
room. You can turn it on again there at any time.
Streams and pages that play in your browser are your browser's connections.

HOM3 sends no telemetry and nothing to its makers.

### By itself, while AIRGAP is off

| Service | When | What it receives |
|---|---|---|
| Public chain nodes for Ethereum, Arbitrum, Base and Optimism: PublicNode, dRPC, Ankr, base.org, arbitrum.io, optimism.io | Every two minutes | Read requests for public trading pools |
| CoinGecko | Every two minutes, with the pools | A price query for ether |
| SEC EDGAR | At each start and once a day | A request for new Form D filings, signed "HOM3-Research" with a contact address: HOM3's, or yours from SEC_CONTACT in .env |
| TechCrunch | At each start and once a day | A request for its venture news feed |
| Polymarket | At each start and every six hours, for Paulie's paper trades; more often while a paper trade is open | Public market queries |
| OpenTimestamps calendars: a.pool and b.pool.opentimestamps.org, a.pool.eternitywall.com, btc.calendar.catallaxy.com | About hourly, once your logbook has new entries | A hash of a batch of logbook signatures, never their content |
| DefiLlama | After 4 pm Pacific, once a day, for the end-of-day report | A query for trading volumes |
| Ollama's cloud, through the Ollama on your machine | After 4 pm Pacific, once a day, if your Ollama is signed in to its cloud and has the cloud model set in HOM3 | The day's market signals and watchlist alerts, for a written summary |

### While a page is open

| Service | Page | What it receives |
|---|---|---|
| CoinGecko | Every page (the Bitcoin price at the top), and the market pages | Price queries |
| Polymarket, Hyperliquid, dYdX, Jupiter, DexScreener, DefiLlama | Dashboard, Arbie, SolSurfer, Messages | Public market queries |

### When you ask, or set it up

| Service | Used by | What it receives |
|---|---|---|
| Yahoo Finance, FRED, CoinGecko, DefiLlama, Polymarket | Research, and what you put on your watchlist (checked every five minutes) | The symbols you look up |
| CNBC, MarketWatch, Yahoo Finance, New York Times, NPR, Seeking Alpha | Research news | Feed requests |
| SEC EDGAR | VC database | Your search |
| blockstream.info and public chain nodes (also LlamaRPC and Solana's) | Vault balances | The public addresses you added |
| blockstream.info, mempool.space | Checking a logbook timestamp's Bitcoin block | The block number |
| polygon-rpc.com, eth.llamarpc.com, ipfs.io | NFT library | The contract, the token and the content address |
| Radio Browser directory, and the stations you pick (K-LOVE, NPR, BBC World Service, KEXP, SomaFM and others) | Music | Your searches, and requests for the song title. The stream itself plays in your browser |
| Anthropic, OpenAI, Google Gemini, Runway | AI, once you add your own key | What you send to that provider |
| Ollama's cloud, through the Ollama on your machine | Bots and models whose name ends in "cloud" | What you send to them |
| Ayrshare | Social publishing, once you connect an account and open the posting gate | The posts you send |
| Twitch, or an IRC server you name | Stream chat | The channel you join |
| Hugging Face | Voice models | File requests |
| NASA JPL / NAIF | scripts/fetch_ephemeris (HOM3 already comes with the file) | A file request |
| unpkg.com | Sandbox page, when you press its button | Script requests from your browser |
| Websites you open or watch, your e-mail server, your peers' addresses, a witness server you run | Portal, Site watch, E-mail, Comms, Security | What those features send |

## 6. License texts

### MIT License

It applies to the parts marked MIT in sections 1 and 2, and to libuv, with these copyright
notices:

- Piper and Piper voices: Copyright (c) 2022 Michael Hansen
- piper-phonemize: Copyright (c) 2023 Michael Hansen
- libtashkeel: Copyright (c) 2023 Musharraf
- fmt: Copyright (c) 2012 - present, Victor Zverovich and {fmt} contributors
- JSON for Modern C++: Copyright (c) Niels Lohmann
- spdlog: Copyright (c) 2016 Gabi Melman
- ONNX Runtime: Copyright (c) Microsoft Corporation
- whisper.cpp and ggml: Copyright (c) 2023-2024 The ggml authors
- Whisper model weights: Copyright (c) 2022 OpenAI
- libuv, inside the uvloop wheel: Copyright (c) 2015-present libuv project contributors

```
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

### zlib License (SDL2)

```
Copyright (C) 1997-2023 Sam Lantinga <slouken@libsdl.org>

This software is provided 'as-is', without any express or implied
warranty.  In no event will the authors be held liable for any damages
arising from the use of this software.

Permission is granted to anyone to use this software for any purpose,
including commercial applications, and to alter it and redistribute it
freely, subject to the following restrictions:

1. The origin of this software must not be misrepresented; you must not
   claim that you wrote the original software. If you use this software
   in a product, an acknowledgment in the product documentation would be
   appreciated but is not required.
2. Altered source versions must be plainly marked as such, and must not be
   misrepresented as being the original software.
3. This notice may not be removed or altered from any source distribution.
```

### BSD 3-Clause License (pyserial)

```
Copyright (c) 2001-2020 Chris Liechti <cliechti@gmx.net>
All Rights Reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

  * Redistributions of source code must retain the above copyright
    notice, this list of conditions and the following disclaimer.

  * Redistributions in binary form must reproduce the above
    copyright notice, this list of conditions and the following
    disclaimer in the documentation and/or other materials provided
    with the distribution.

  * Neither the name of the copyright holder nor the names of its
    contributors may be used to endorse or promote products derived
    from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### GNU General Public License, version 3 (eSpeak NG)

```
                    GNU GENERAL PUBLIC LICENSE
                       Version 3, 29 June 2007

 Copyright (C) 2007 Free Software Foundation, Inc. <https://fsf.org/>
 Everyone is permitted to copy and distribute verbatim copies
 of this license document, but changing it is not allowed.

                            Preamble

  The GNU General Public License is a free, copyleft license for
software and other kinds of works.

  The licenses for most software and other practical works are designed
to take away your freedom to share and change the works.  By contrast,
the GNU General Public License is intended to guarantee your freedom to
share and change all versions of a program--to make sure it remains free
software for all its users.  We, the Free Software Foundation, use the
GNU General Public License for most of our software; it applies also to
any other work released this way by its authors.  You can apply it to
your programs, too.

  When we speak of free software, we are referring to freedom, not
price.  Our General Public Licenses are designed to make sure that you
have the freedom to distribute copies of free software (and charge for
them if you wish), that you receive source code or can get it if you
want it, that you can change the software or use pieces of it in new
free programs, and that you know you can do these things.

  To protect your rights, we need to prevent others from denying you
these rights or asking you to surrender the rights.  Therefore, you have
certain responsibilities if you distribute copies of the software, or if
you modify it: responsibilities to respect the freedom of others.

  For example, if you distribute copies of such a program, whether
gratis or for a fee, you must pass on to the recipients the same
freedoms that you received.  You must make sure that they, too, receive
or can get the source code.  And you must show them these terms so they
know their rights.

  Developers that use the GNU GPL protect your rights with two steps:
(1) assert copyright on the software, and (2) offer you this License
giving you legal permission to copy, distribute and/or modify it.

  For the developers' and authors' protection, the GPL clearly explains
that there is no warranty for this free software.  For both users' and
authors' sake, the GPL requires that modified versions be marked as
changed, so that their problems will not be attributed erroneously to
authors of previous versions.

  Some devices are designed to deny users access to install or run
modified versions of the software inside them, although the manufacturer
can do so.  This is fundamentally incompatible with the aim of
protecting users' freedom to change the software.  The systematic
pattern of such abuse occurs in the area of products for individuals to
use, which is precisely where it is most unacceptable.  Therefore, we
have designed this version of the GPL to prohibit the practice for those
products.  If such problems arise substantially in other domains, we
stand ready to extend this provision to those domains in future versions
of the GPL, as needed to protect the freedom of users.

  Finally, every program is threatened constantly by software patents.
States should not allow patents to restrict development and use of
software on general-purpose computers, but in those that do, we wish to
avoid the special danger that patents applied to a free program could
make it effectively proprietary.  To prevent this, the GPL assures that
patents cannot be used to render the program non-free.

  The precise terms and conditions for copying, distribution and
modification follow.

                       TERMS AND CONDITIONS

  0. Definitions.

  "This License" refers to version 3 of the GNU General Public License.

  "Copyright" also means copyright-like laws that apply to other kinds of
works, such as semiconductor masks.

  "The Program" refers to any copyrightable work licensed under this
License.  Each licensee is addressed as "you".  "Licensees" and
"recipients" may be individuals or organizations.

  To "modify" a work means to copy from or adapt all or part of the work
in a fashion requiring copyright permission, other than the making of an
exact copy.  The resulting work is called a "modified version" of the
earlier work or a work "based on" the earlier work.

  A "covered work" means either the unmodified Program or a work based
on the Program.

  To "propagate" a work means to do anything with it that, without
permission, would make you directly or secondarily liable for
infringement under applicable copyright law, except executing it on a
computer or modifying a private copy.  Propagation includes copying,
distribution (with or without modification), making available to the
public, and in some countries other activities as well.

  To "convey" a work means any kind of propagation that enables other
parties to make or receive copies.  Mere interaction with a user through
a computer network, with no transfer of a copy, is not conveying.

  An interactive user interface displays "Appropriate Legal Notices"
to the extent that it includes a convenient and prominently visible
feature that (1) displays an appropriate copyright notice, and (2)
tells the user that there is no warranty for the work (except to the
extent that warranties are provided), that licensees may convey the
work under this License, and how to view a copy of this License.  If
the interface presents a list of user commands or options, such as a
menu, a prominent item in the list meets this criterion.

  1. Source Code.

  The "source code" for a work means the preferred form of the work
for making modifications to it.  "Object code" means any non-source
form of a work.

  A "Standard Interface" means an interface that either is an official
standard defined by a recognized standards body, or, in the case of
interfaces specified for a particular programming language, one that
is widely used among developers working in that language.

  The "System Libraries" of an executable work include anything, other
than the work as a whole, that (a) is included in the normal form of
packaging a Major Component, but which is not part of that Major
Component, and (b) serves only to enable use of the work with that
Major Component, or to implement a Standard Interface for which an
implementation is available to the public in source code form.  A
"Major Component", in this context, means a major essential component
(kernel, window system, and so on) of the specific operating system
(if any) on which the executable work runs, or a compiler used to
produce the work, or an object code interpreter used to run it.

  The "Corresponding Source" for a work in object code form means all
the source code needed to generate, install, and (for an executable
work) run the object code and to modify the work, including scripts to
control those activities.  However, it does not include the work's
System Libraries, or general-purpose tools or generally available free
programs which are used unmodified in performing those activities but
which are not part of the work.  For example, Corresponding Source
includes interface definition files associated with source files for
the work, and the source code for shared libraries and dynamically
linked subprograms that the work is specifically designed to require,
such as by intimate data communication or control flow between those
subprograms and other parts of the work.

  The Corresponding Source need not include anything that users
can regenerate automatically from other parts of the Corresponding
Source.

  The Corresponding Source for a work in source code form is that
same work.

  2. Basic Permissions.

  All rights granted under this License are granted for the term of
copyright on the Program, and are irrevocable provided the stated
conditions are met.  This License explicitly affirms your unlimited
permission to run the unmodified Program.  The output from running a
covered work is covered by this License only if the output, given its
content, constitutes a covered work.  This License acknowledges your
rights of fair use or other equivalent, as provided by copyright law.

  You may make, run and propagate covered works that you do not
convey, without conditions so long as your license otherwise remains
in force.  You may convey covered works to others for the sole purpose
of having them make modifications exclusively for you, or provide you
with facilities for running those works, provided that you comply with
the terms of this License in conveying all material for which you do
not control copyright.  Those thus making or running the covered works
for you must do so exclusively on your behalf, under your direction
and control, on terms that prohibit them from making any copies of
your copyrighted material outside their relationship with you.

  Conveying under any other circumstances is permitted solely under
the conditions stated below.  Sublicensing is not allowed; section 10
makes it unnecessary.

  3. Protecting Users' Legal Rights From Anti-Circumvention Law.

  No covered work shall be deemed part of an effective technological
measure under any applicable law fulfilling obligations under article
11 of the WIPO copyright treaty adopted on 20 December 1996, or
similar laws prohibiting or restricting circumvention of such
measures.

  When you convey a covered work, you waive any legal power to forbid
circumvention of technological measures to the extent such circumvention
is effected by exercising rights under this License with respect to
the covered work, and you disclaim any intention to limit operation or
modification of the work as a means of enforcing, against the work's
users, your or third parties' legal rights to forbid circumvention of
technological measures.

  4. Conveying Verbatim Copies.

  You may convey verbatim copies of the Program's source code as you
receive it, in any medium, provided that you conspicuously and
appropriately publish on each copy an appropriate copyright notice;
keep intact all notices stating that this License and any
non-permissive terms added in accord with section 7 apply to the code;
keep intact all notices of the absence of any warranty; and give all
recipients a copy of this License along with the Program.

  You may charge any price or no price for each copy that you convey,
and you may offer support or warranty protection for a fee.

  5. Conveying Modified Source Versions.

  You may convey a work based on the Program, or the modifications to
produce it from the Program, in the form of source code under the
terms of section 4, provided that you also meet all of these conditions:

    a) The work must carry prominent notices stating that you modified
    it, and giving a relevant date.

    b) The work must carry prominent notices stating that it is
    released under this License and any conditions added under section
    7.  This requirement modifies the requirement in section 4 to
    "keep intact all notices".

    c) You must license the entire work, as a whole, under this
    License to anyone who comes into possession of a copy.  This
    License will therefore apply, along with any applicable section 7
    additional terms, to the whole of the work, and all its parts,
    regardless of how they are packaged.  This License gives no
    permission to license the work in any other way, but it does not
    invalidate such permission if you have separately received it.

    d) If the work has interactive user interfaces, each must display
    Appropriate Legal Notices; however, if the Program has interactive
    interfaces that do not display Appropriate Legal Notices, your
    work need not make them do so.

  A compilation of a covered work with other separate and independent
works, which are not by their nature extensions of the covered work,
and which are not combined with it such as to form a larger program,
in or on a volume of a storage or distribution medium, is called an
"aggregate" if the compilation and its resulting copyright are not
used to limit the access or legal rights of the compilation's users
beyond what the individual works permit.  Inclusion of a covered work
in an aggregate does not cause this License to apply to the other
parts of the aggregate.

  6. Conveying Non-Source Forms.

  You may convey a covered work in object code form under the terms
of sections 4 and 5, provided that you also convey the
machine-readable Corresponding Source under the terms of this License,
in one of these ways:

    a) Convey the object code in, or embodied in, a physical product
    (including a physical distribution medium), accompanied by the
    Corresponding Source fixed on a durable physical medium
    customarily used for software interchange.

    b) Convey the object code in, or embodied in, a physical product
    (including a physical distribution medium), accompanied by a
    written offer, valid for at least three years and valid for as
    long as you offer spare parts or customer support for that product
    model, to give anyone who possesses the object code either (1) a
    copy of the Corresponding Source for all the software in the
    product that is covered by this License, on a durable physical
    medium customarily used for software interchange, for a price no
    more than your reasonable cost of physically performing this
    conveying of source, or (2) access to copy the
    Corresponding Source from a network server at no charge.

    c) Convey individual copies of the object code with a copy of the
    written offer to provide the Corresponding Source.  This
    alternative is allowed only occasionally and noncommercially, and
    only if you received the object code with such an offer, in accord
    with subsection 6b.

    d) Convey the object code by offering access from a designated
    place (gratis or for a charge), and offer equivalent access to the
    Corresponding Source in the same way through the same place at no
    further charge.  You need not require recipients to copy the
    Corresponding Source along with the object code.  If the place to
    copy the object code is a network server, the Corresponding Source
    may be on a different server (operated by you or a third party)
    that supports equivalent copying facilities, provided you maintain
    clear directions next to the object code saying where to find the
    Corresponding Source.  Regardless of what server hosts the
    Corresponding Source, you remain obligated to ensure that it is
    available for as long as needed to satisfy these requirements.

    e) Convey the object code using peer-to-peer transmission, provided
    you inform other peers where the object code and Corresponding
    Source of the work are being offered to the general public at no
    charge under subsection 6d.

  A separable portion of the object code, whose source code is excluded
from the Corresponding Source as a System Library, need not be
included in conveying the object code work.

  A "User Product" is either (1) a "consumer product", which means any
tangible personal property which is normally used for personal, family,
or household purposes, or (2) anything designed or sold for incorporation
into a dwelling.  In determining whether a product is a consumer product,
doubtful cases shall be resolved in favor of coverage.  For a particular
product received by a particular user, "normally used" refers to a
typical or common use of that class of product, regardless of the status
of the particular user or of the way in which the particular user
actually uses, or expects or is expected to use, the product.  A product
is a consumer product regardless of whether the product has substantial
commercial, industrial or non-consumer uses, unless such uses represent
the only significant mode of use of the product.

  "Installation Information" for a User Product means any methods,
procedures, authorization keys, or other information required to install
and execute modified versions of a covered work in that User Product from
a modified version of its Corresponding Source.  The information must
suffice to ensure that the continued functioning of the modified object
code is in no case prevented or interfered with solely because
modification has been made.

  If you convey an object code work under this section in, or with, or
specifically for use in, a User Product, and the conveying occurs as
part of a transaction in which the right of possession and use of the
User Product is transferred to the recipient in perpetuity or for a
fixed term (regardless of how the transaction is characterized), the
Corresponding Source conveyed under this section must be accompanied
by the Installation Information.  But this requirement does not apply
if neither you nor any third party retains the ability to install
modified object code on the User Product (for example, the work has
been installed in ROM).

  The requirement to provide Installation Information does not include a
requirement to continue to provide support service, warranty, or updates
for a work that has been modified or installed by the recipient, or for
the User Product in which it has been modified or installed.  Access to a
network may be denied when the modification itself materially and
adversely affects the operation of the network or violates the rules and
protocols for communication across the network.

  Corresponding Source conveyed, and Installation Information provided,
in accord with this section must be in a format that is publicly
documented (and with an implementation available to the public in
source code form), and must require no special password or key for
unpacking, reading or copying.

  7. Additional Terms.

  "Additional permissions" are terms that supplement the terms of this
License by making exceptions from one or more of its conditions.
Additional permissions that are applicable to the entire Program shall
be treated as though they were included in this License, to the extent
that they are valid under applicable law.  If additional permissions
apply only to part of the Program, that part may be used separately
under those permissions, but the entire Program remains governed by
this License without regard to the additional permissions.

  When you convey a copy of a covered work, you may at your option
remove any additional permissions from that copy, or from any part of
it.  (Additional permissions may be written to require their own
removal in certain cases when you modify the work.)  You may place
additional permissions on material, added by you to a covered work,
for which you have or can give appropriate copyright permission.

  Notwithstanding any other provision of this License, for material you
add to a covered work, you may (if authorized by the copyright holders of
that material) supplement the terms of this License with terms:

    a) Disclaiming warranty or limiting liability differently from the
    terms of sections 15 and 16 of this License; or

    b) Requiring preservation of specified reasonable legal notices or
    author attributions in that material or in the Appropriate Legal
    Notices displayed by works containing it; or

    c) Prohibiting misrepresentation of the origin of that material, or
    requiring that modified versions of such material be marked in
    reasonable ways as different from the original version; or

    d) Limiting the use for publicity purposes of names of licensors or
    authors of the material; or

    e) Declining to grant rights under trademark law for use of some
    trade names, trademarks, or service marks; or

    f) Requiring indemnification of licensors and authors of that
    material by anyone who conveys the material (or modified versions of
    it) with contractual assumptions of liability to the recipient, for
    any liability that these contractual assumptions directly impose on
    those licensors and authors.

  All other non-permissive additional terms are considered "further
restrictions" within the meaning of section 10.  If the Program as you
received it, or any part of it, contains a notice stating that it is
governed by this License along with a term that is a further
restriction, you may remove that term.  If a license document contains
a further restriction but permits relicensing or conveying under this
License, you may add to a covered work material governed by the terms
of that license document, provided that the further restriction does
not survive such relicensing or conveying.

  If you add terms to a covered work in accord with this section, you
must place, in the relevant source files, a statement of the
additional terms that apply to those files, or a notice indicating
where to find the applicable terms.

  Additional terms, permissive or non-permissive, may be stated in the
form of a separately written license, or stated as exceptions;
the above requirements apply either way.

  8. Termination.

  You may not propagate or modify a covered work except as expressly
provided under this License.  Any attempt otherwise to propagate or
modify it is void, and will automatically terminate your rights under
this License (including any patent licenses granted under the third
paragraph of section 11).

  However, if you cease all violation of this License, then your
license from a particular copyright holder is reinstated (a)
provisionally, unless and until the copyright holder explicitly and
finally terminates your license, and (b) permanently, if the copyright
holder fails to notify you of the violation by some reasonable means
prior to 60 days after the cessation.

  Moreover, your license from a particular copyright holder is
reinstated permanently if the copyright holder notifies you of the
violation by some reasonable means, this is the first time you have
received notice of violation of this License (for any work) from that
copyright holder, and you cure the violation prior to 30 days after
your receipt of the notice.

  Termination of your rights under this section does not terminate the
licenses of parties who have received copies or rights from you under
this License.  If your rights have been terminated and not permanently
reinstated, you do not qualify to receive new licenses for the same
material under section 10.

  9. Acceptance Not Required for Having Copies.

  You are not required to accept this License in order to receive or
run a copy of the Program.  Ancillary propagation of a covered work
occurring solely as a consequence of using peer-to-peer transmission
to receive a copy likewise does not require acceptance.  However,
nothing other than this License grants you permission to propagate or
modify any covered work.  These actions infringe copyright if you do
not accept this License.  Therefore, by modifying or propagating a
covered work, you indicate your acceptance of this License to do so.

  10. Automatic Licensing of Downstream Recipients.

  Each time you convey a covered work, the recipient automatically
receives a license from the original licensors, to run, modify and
propagate that work, subject to this License.  You are not responsible
for enforcing compliance by third parties with this License.

  An "entity transaction" is a transaction transferring control of an
organization, or substantially all assets of one, or subdividing an
organization, or merging organizations.  If propagation of a covered
work results from an entity transaction, each party to that
transaction who receives a copy of the work also receives whatever
licenses to the work the party's predecessor in interest had or could
give under the previous paragraph, plus a right to possession of the
Corresponding Source of the work from the predecessor in interest, if
the predecessor has it or can get it with reasonable efforts.

  You may not impose any further restrictions on the exercise of the
rights granted or affirmed under this License.  For example, you may
not impose a license fee, royalty, or other charge for exercise of
rights granted under this License, and you may not initiate litigation
(including a cross-claim or counterclaim in a lawsuit) alleging that
any patent claim is infringed by making, using, selling, offering for
sale, or importing the Program or any portion of it.

  11. Patents.

  A "contributor" is a copyright holder who authorizes use under this
License of the Program or a work on which the Program is based.  The
work thus licensed is called the contributor's "contributor version".

  A contributor's "essential patent claims" are all patent claims
owned or controlled by the contributor, whether already acquired or
hereafter acquired, that would be infringed by some manner, permitted
by this License, of making, using, or selling its contributor version,
but do not include claims that would be infringed only as a
consequence of further modification of the contributor version.  For
purposes of this definition, "control" includes the right to grant
patent sublicenses in a manner consistent with the requirements of
this License.

  Each contributor grants you a non-exclusive, worldwide, royalty-free
patent license under the contributor's essential patent claims, to
make, use, sell, offer for sale, import and otherwise run, modify and
propagate the contents of its contributor version.

  In the following three paragraphs, a "patent license" is any express
agreement or commitment, however denominated, not to enforce a patent
(such as an express permission to practice a patent or covenant not to
sue for patent infringement).  To "grant" such a patent license to a
party means to make such an agreement or commitment not to enforce a
patent against the party.

  If you convey a covered work, knowingly relying on a patent license,
and the Corresponding Source of the work is not available for anyone
to copy, free of charge and under the terms of this License, through a
publicly available network server or other readily accessible means,
then you must either (1) cause the Corresponding Source to be so
available, or (2) arrange to deprive yourself of the benefit of the
patent license for this particular work, or (3) arrange, in a manner
consistent with the requirements of this License, to extend the patent
license to downstream recipients.  "Knowingly relying" means you have
actual knowledge that, but for the patent license, your conveying the
covered work in a country, or your recipient's use of the covered work
in a country, would infringe one or more identifiable patents in that
country that you have reason to believe are valid.

  If, pursuant to or in connection with a single transaction or
arrangement, you convey, or propagate by procuring conveyance of, a
covered work, and grant a patent license to some of the parties
receiving the covered work authorizing them to use, propagate, modify
or convey a specific copy of the covered work, then the patent license
you grant is automatically extended to all recipients of the covered
work and works based on it.

  A patent license is "discriminatory" if it does not include within
the scope of its coverage, prohibits the exercise of, or is
conditioned on the non-exercise of one or more of the rights that are
specifically granted under this License.  You may not convey a covered
work if you are a party to an arrangement with a third party that is
in the business of distributing software, under which you make payment
to the third party based on the extent of your activity of conveying
the work, and under which the third party grants, to any of the
parties who would receive the covered work from you, a discriminatory
patent license (a) in connection with copies of the covered work
conveyed by you (or copies made from those copies), or (b) primarily
for and in connection with specific products or compilations that
contain the covered work, unless you entered into that arrangement,
or that patent license was granted, prior to 28 March 2007.

  Nothing in this License shall be construed as excluding or limiting
any implied license or other defenses to infringement that may
otherwise be available to you under applicable patent law.

  12. No Surrender of Others' Freedom.

  If conditions are imposed on you (whether by court order, agreement or
otherwise) that contradict the conditions of this License, they do not
excuse you from the conditions of this License.  If you cannot convey a
covered work so as to satisfy simultaneously your obligations under this
License and any other pertinent obligations, then as a consequence you may
not convey it at all.  For example, if you agree to terms that obligate you
to collect a royalty for further conveying from those to whom you convey
the Program, the only way you could satisfy both those terms and this
License would be to refrain entirely from conveying the Program.

  13. Use with the GNU Affero General Public License.

  Notwithstanding any other provision of this License, you have
permission to link or combine any covered work with a work licensed
under version 3 of the GNU Affero General Public License into a single
combined work, and to convey the resulting work.  The terms of this
License will continue to apply to the part which is the covered work,
but the special requirements of the GNU Affero General Public License,
section 13, concerning interaction through a network will apply to the
combination as such.

  14. Revised Versions of this License.

  The Free Software Foundation may publish revised and/or new versions of
the GNU General Public License from time to time.  Such new versions will
be similar in spirit to the present version, but may differ in detail to
address new problems or concerns.

  Each version is given a distinguishing version number.  If the
Program specifies that a certain numbered version of the GNU General
Public License "or any later version" applies to it, you have the
option of following the terms and conditions either of that numbered
version or of any later version published by the Free Software
Foundation.  If the Program does not specify a version number of the
GNU General Public License, you may choose any version ever published
by the Free Software Foundation.

  If the Program specifies that a proxy can decide which future
versions of the GNU General Public License can be used, that proxy's
public statement of acceptance of a version permanently authorizes you
to choose that version for the Program.

  Later license versions may give you additional or different
permissions.  However, no additional obligations are imposed on any
author or copyright holder as a result of your choosing to follow a
later version.

  15. Disclaimer of Warranty.

  THERE IS NO WARRANTY FOR THE PROGRAM, TO THE EXTENT PERMITTED BY
APPLICABLE LAW.  EXCEPT WHEN OTHERWISE STATED IN WRITING THE COPYRIGHT
HOLDERS AND/OR OTHER PARTIES PROVIDE THE PROGRAM "AS IS" WITHOUT WARRANTY
OF ANY KIND, EITHER EXPRESSED OR IMPLIED, INCLUDING, BUT NOT LIMITED TO,
THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR
PURPOSE.  THE ENTIRE RISK AS TO THE QUALITY AND PERFORMANCE OF THE PROGRAM
IS WITH YOU.  SHOULD THE PROGRAM PROVE DEFECTIVE, YOU ASSUME THE COST OF
ALL NECESSARY SERVICING, REPAIR OR CORRECTION.

  16. Limitation of Liability.

  IN NO EVENT UNLESS REQUIRED BY APPLICABLE LAW OR AGREED TO IN WRITING
WILL ANY COPYRIGHT HOLDER, OR ANY OTHER PARTY WHO MODIFIES AND/OR CONVEYS
THE PROGRAM AS PERMITTED ABOVE, BE LIABLE TO YOU FOR DAMAGES, INCLUDING ANY
GENERAL, SPECIAL, INCIDENTAL OR CONSEQUENTIAL DAMAGES ARISING OUT OF THE
USE OR INABILITY TO USE THE PROGRAM (INCLUDING BUT NOT LIMITED TO LOSS OF
DATA OR DATA BEING RENDERED INACCURATE OR LOSSES SUSTAINED BY YOU OR THIRD
PARTIES OR A FAILURE OF THE PROGRAM TO OPERATE WITH ANY OTHER PROGRAMS),
EVEN IF SUCH HOLDER OR OTHER PARTY HAS BEEN ADVISED OF THE POSSIBILITY OF
SUCH DAMAGES.

  17. Interpretation of Sections 15 and 16.

  If the disclaimer of warranty and limitation of liability provided
above cannot be given local legal effect according to their terms,
reviewing courts shall apply local law that most closely approximates
an absolute waiver of all civil liability in connection with the
Program, unless a warranty or assumption of liability accompanies a
copy of the Program in return for a fee.

                     END OF TERMS AND CONDITIONS

            How to Apply These Terms to Your New Programs

  If you develop a new program, and you want it to be of the greatest
possible use to the public, the best way to achieve this is to make it
free software which everyone can redistribute and change under these terms.

  To do so, attach the following notices to the program.  It is safest
to attach them to the start of each source file to most effectively
state the exclusion of warranty; and each file should have at least
the "copyright" line and a pointer to where the full notice is found.

    <one line to give the program's name and a brief idea of what it does.>
    Copyright (C) <year>  <name of author>

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation, either version 3 of the License, or
    (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License
    along with this program.  If not, see <https://www.gnu.org/licenses/>.

Also add information on how to contact you by electronic and paper mail.

  If the program does terminal interaction, make it output a short
notice like this when it starts in an interactive mode:

    <program>  Copyright (C) <year>  <name of author>
    This program comes with ABSOLUTELY NO WARRANTY; for details type `show w'.
    This is free software, and you are welcome to redistribute it
    under certain conditions; type `show c' for details.

The hypothetical commands `show w' and `show c' should show the appropriate
parts of the General Public License.  Of course, your program's commands
might be different; for a GUI interface, you would use an "about box".

  You should also get your employer (if you work as a programmer) or school,
if any, to sign a "copyright disclaimer" for the program, if necessary.
For more information on this, and how to apply and follow the GNU GPL, see
<https://www.gnu.org/licenses/>.

  The GNU General Public License does not permit incorporating your program
into proprietary programs.  If your program is a subroutine library, you
may consider it more useful to permit linking proprietary applications with
the library.  If this is what you want to do, use the GNU Lesser General
Public License instead of this License.  But first, please read
<https://www.gnu.org/licenses/why-not-lgpl.html>.
```
