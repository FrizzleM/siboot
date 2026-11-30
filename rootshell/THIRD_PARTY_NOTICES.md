# Third-party notices

## BariStore

Most of this program's engine is [BariStore](https://github.com/barismd/BariStore)'s
code, from its 1.2.0 for rootshell (main, 2026-11-28), under the MIT licence
below: `src/rt`, `src/rootshell`, `src/net.rs`, `src/http.rs`, `src/mdns.rs`,
`src/log.rs`, `src/state.rs`, `src/der.rs`, `src/srp.rs`, `src/siphash.rs`,
`src/pairing` (but `fake_iphone.rs`), `src/device` (JIT and its XPC included),
`src/apple`, `src/sign` (the .p12 reader and writer included), `src/sources.rs`
(BariStore's `store.rs`, its sources), `assets/certs` and
`scripts/rootshell.mjs`; `src/app.rs` and `src/install.rs` follow its `app.rs`
and its install. siboot changed it where it differs from a store: its names,
`~/.siboot`, the certificate's machine name ("siboot"), HTTP requests that
don't follow a redirect, lockdownd's values for the device, the .p12 reader
narrowed to the key SideStore sends, and signing that follows SideInstaller's
rules (below). BariStore's own notices (its README links them) say which
projects its code reads protocols and behaviour from; siboot adds none.

```
MIT License

Copyright (c) 2026 BariStore contributors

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

siboot's own parts (`src/main.rs`, `src/app.rs`, `src/catalog.rs`,
`src/handoff.rs`, `src/install.rs`, `src/update.rs`, `src/web.rs`,
`src/web.html`, `src/pairing/fake_iphone.rs`, `install.sh`) are siboot's, as
siboot for Open Minis ([`../minis`](../minis)) is, MIT.

## SideInstaller

siboot is [SideInstaller by FrizzleM](https://github.com/FrizzleM/SideInstaller)
from a terminal, and takes from it, under its licence below:

- **Its art**: `assets/art/`, twelve of the logos in its `Assets.xcassets`
  (the app's, each app it installs, each tool's), scaled to 128 pixels.
- **Its design**: the page draws SideInstaller's Install, Tools and About tabs,
  its Settings, its eight install steps and its popups with the colours, shapes
  and words of its SwiftUI views (`Theme.swift`, `ContentView.swift`,
  `RootView.swift` and the tools' views), redrawn as one web page.
- **How it installs and sets up each app**: where each build is downloaded
  from, how each is signed (App IDs, Increased Memory Limit, app groups, the
  entitlements and files SideStore, LiveContainer, AltStore, StikStore and
  Madeira read), what each is handed afterwards (the pairing file, the
  sign-in, the certificate), and the capabilities a free Apple ID can be
  granted: read from its Swift and its Rust core and written again in Rust
  for rootshell (`src/catalog.rs`, `src/install.rs`, `src/handoff.rs`,
  `src/app.rs`).

siboot downloads SideInstaller's own releases from its GitHub releases when it
installs them; it doesn't redistribute them.

```
# SideInstaller License

Copyright (c) 2026 FrizzleM

## 1. Definitions

- **"Software"** means the SideInstaller source code, in whole or in part, including any modifications or derivative works.
- **"Official Releases"** means compiled binaries, IPA files, or other packaged builds of SideInstaller published by the copyright holder (e.g. via GitHub Releases).
- **"Commercial Use"** means any use of the Software or Official Releases that is intended for, or directed toward, commercial advantage or monetary compensation. This includes, but is not limited to: selling the Software or access to it, charging for installation services based on it, bundling it in paid products, or monetizing it through advertising, subscriptions, or donations tied to redistributed copies.

## 2. Grant of Rights

Subject to the conditions below, permission is hereby granted, free of charge, to any person obtaining a copy of the Software to:

- Use, run, and study the Software for personal, educational, and non-commercial purposes;
- Copy and modify the Software;
- Incorporate the Software, in whole or in part, into their own projects;
- Distribute the Software or derivative works **in source code form**, provided this license and the copyright notice above are included and the changes made are clearly indicated.

## 3. Restrictions

The following are **prohibited without prior written authorization** from the copyright holder:

1. **Commercial Use / Monetization.** Any Commercial Use of the Software, of derivative works, or of Official Releases.
2. **Redistribution of Official Releases.** Rehosting, mirroring, repackaging, re-signing, or otherwise redistributing Official Releases (including IPA files), whether modified or unmodified, on any website, app repository, altstore source, file host, or other distribution channel.

Authorization requests may be directed to the copyright holder via the official SideInstaller repository (github.com/FrizzleM). Any authorization granted applies only to the specific use described and may be revoked for non-compliance.

## 4. Attribution

Projects that incorporate the Software must credit "SideInstaller by FrizzleM" and link to the official repository in their documentation or about section.

## 5. Termination

Any violation of this license automatically terminates the rights granted in Section 2. Rights may be reinstated only at the discretion of the copyright holder.

## 6. Disclaimer of Warranty and Liability

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

## Libraries in the program

All permissive. From `cargo tree -e normal --target wasm32-wasip1 --prefix none
--format '{p} {l}'` (104 crates on 2026-11-29):

| Licence | Crates |
|---|---|
| MIT and/or Apache-2.0 (incl. 0BSD, BSD-2-Clause, Unlicense and Zlib alternatives) | 96 |
| BSD-3-Clause (dalek's `curve25519-dalek`, `ed25519-dalek`, `x25519-dalek`; `subtle`) | 4 |
| Apache-2.0 (`zopfli`, through `zip`) | 1 |
| Zlib (`zlib-rs`, flate2's deflate) | 1 |
| MIT OR Apache-2.0, AND Unicode-3.0 (`unicode-ident`, at build time) | 1 |
| Apache-2.0 WITH LLVM-exception alternatives (`wasi`) | 1 |

Each crate's licence text is in its source package on crates.io. TLS is
rootshell's (Network.framework); the program carries none.

Test-only (not in the program): `idevice-srp` (MIT OR Apache-2.0, an SRP client
the fake iPhone and the SRP tests use) and `smoltcp` (0BSD, a TCP peer).
`scripts/rootshell.mjs` downloads rootshell's `Resources/Wasm/wasm-worker.js`
(kitknox/rootshell, MIT) at a fixed commit when it runs, to run the tests as
rootshell does; it isn't copied here.

## Apple certificates (`assets/certs/`)

Apple Root CA, Apple Root CA - G3 and the Apple Worldwide Developer Relations
intermediates G2–G6: Apple's public CA certificates, to complete code-signing
chains.
