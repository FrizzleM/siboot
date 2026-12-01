# siboot for rootshell

> [!NOTE]
> **Discontinued.** rootshell 1.0.17 (28 November 2026) took WebAssembly out, which this build runs
> on, so it no longer starts in a current rootshell. siboot runs in a-Shell now:
> [`../ashell`](../ashell#readme). This build is kept as it was at siboot 1.0.0.

SideInstaller, from a terminal. siboot installs SideInstaller, SideStore,
LiveContainer + SideStore, Madeira, AltStore or any IPA onto the iPhone it
runs on, signed with your own Apple Account, from
[rootshell](https://apps.apple.com/app/id6755794662) (free, App Store): no
computer, no certificate, no other app to pair with. It also has SideInstaller's
tools, in SideInstaller's design: sideloaded apps and their refresh,
certificates, pairing, JIT, entitlements and sources.

It's one WebAssembly program that rootshell runs, the way
[BariStore](https://github.com/barismd/BariStore) runs there
([below](#how-it-runs-in-rootshell)), and shows its app as a page in Safari.
The first siboot ran in Open Minis ([`../minis`](../minis)), which Apple
removed from the App Store; that build is kept, discontinued.

## Running it

Needs iOS 27 or later, Wi-Fi, and, from the App Store, rootshell and
[LocalDevVPN](https://apps.apple.com/app/id6755608044). Before the first run:

1. **Developer Mode: On** (Settings › Privacy & Security › Developer Mode, then
   Restart). Not listed? It shows once siboot is waiting to pair, so turn it on
   then; the iPhone restarts, and the next run keeps the pairing.
2. **LocalDevVPN:** on Wi-Fi, open it and tap **Connect**.
3. **rootshell › Settings › General:** Location Diary Mode **On** (it keeps
   siboot running behind Safari and Settings), Terminal Notifications **On**
   (the pairing code comes as one).
4. **rootshell › Settings › Terminal:** Open Links from Programs **On** (siboot
   opens its page in Safari by itself).
5. **Local Network:** tap **Allow** when rootshell asks.

Then paste this line into rootshell and press Return:

```sh
sh -c "$(curl -fsSL https://raw.githubusercontent.com/FrizzleM/siboot/main/rootshell/install.sh)"
```

The first time, the terminal shows the same list; press Return. siboot opens its
page in Safari ([below](#the-app)); without Open Links from Programs, touch and
hold **Open siboot** in rootshell and tap Open Link. Pick the app on the Install
tab and tap **Install**.

The first install pairs this iPhone with siboot: tap **Start pairing**, open
Settings › Privacy & Security › Developer Mode, scroll to the bottom, tap
**Pair with siboot**, and enter your passcode, then the 6-digit code siboot
shows (it also comes as a notification). Go back to Safari once Settings says
it's paired; siboot keeps the pairing and doesn't ask again. Then your Apple
Account email, password and verification code, and, if the account is on more
than one developer team, which team signs. siboot keeps the sign-in Apple gives
back, never the password, and asks again only once that runs out. After the
first install, trust your Apple Account in Settings › General › VPN & Device
Management. A free account's apps last 7 days (My apps refreshes them); a
paid team's last a year.

[`install.sh`](install.sh) downloads [`bin/siboot.wasm`](bin) from this
repository (from jsDelivr where raw.githubusercontent.com is blocked), has it
check itself against the SHA-256 the script carries (rootshell has no
`sha256sum`), keeps it at `~/bin/siboot.wasm`, puts a `siboot` command in
`~/.rootshellrc`, and runs it.

| Command | |
|---|---|
| `siboot` | Opens siboot. Typed while siboot runs in another tab, it opens that one's page. |
| `siboot update` | Puts the published build in place of this one (also: About › Check for updates, or the install line again). |
| `siboot log` | Prints siboot's log, to share when something goes wrong. |
| `siboot --version` | Its version. |

siboot runs in its tab until it's quit: Settings › **Quit siboot**, Ctrl-C, or
ten minutes with neither the page open nor anything running.

## The app

SideInstaller's tabs, drawn as SideInstaller draws them (its colours, its art,
its words), with the gear for Settings at the top.

### Install

The app to install, from a menu with each app's icon: SideInstaller,
SideStore, LiveContainer + SideStore, Madeira, AltStore, or **Custom .ipa**.
**Stable** or **Nightly** where an app has both. A custom IPA is picked from
Files (it's sent to siboot on this iPhone) or downloaded from a pasted link; an
IPA of one of SideInstaller's apps is set up as that app's own download is.
**Advanced** picks an older version (GitHub's releases; AltStore's own source;
Madeira's builds of main for Nightly).

**Install** runs SideInstaller's eight steps on a timeline, each with what it's
doing and a progress bar: Connect the VPN, Get pairing file, Open the device
link, Sign in to Apple ID, Download, Sign the app, Install, Finish setup.
**Cancel** stops it. Questions come as SideInstaller's popups: the pairing
card, then the code in large digits while Settings waits for it; the sign-in
with the email keyboard and the password as dots; the verification code in six
boxes that send themselves (marked as a one-time code, which iOS can fill from
Messages) with Apple's other ways under them; the team; the certificate to
revoke when the account has no room for another (nothing is revoked without
asking); the App ID a custom IPA will use. It ends in a popup: the trust step
the first time, an **Open** button, and, for LiveContainer, a link that gives
it the certificate for its JIT-less mode. A stop says what to do about it, with
a button where one helps (show Developer Mode in Settings, say).

Each app is signed as SideInstaller signs it, and handed what SideInstaller
hands it ([`src/install.rs`](src/install.rs), [`src/handoff.rs`](src/handoff.rs)):

| App | From | Signed with | Handed after the install |
|---|---|---|---|
| SideInstaller | its latest GitHub release | an app group | the pairing file, marked imported |
| SideStore | GitHub, stable or nightly | an app group; siboot's certificate inside (`ALTCertificate.p12`), as AltServer gives it | the pairing file, its anisette server set, and the certificate as its account (for builds that import one), so it refreshes itself |
| LiveContainer + SideStore | GitHub, stable or nightly | the same for the SideStore inside; LiveContainer's keychain groups | the same, in the SideStore inside; LiveContainer's certificate link |
| Madeira | its release from 0.2.0, or its newest build of main | Increased Memory Limit, which it needs; no app group | the pairing file, and its signing account when the build reads one |
| AltStore | apps.altstore.io, from 2.3, for this iOS | an app group; the certificate, the device ID and the pairing, as AltServer gives them | the pairing file |
| Custom | Files or a link | its own App ID | as above when it's one of these |

Every app has one App ID, its identifier with the team after it, made only when
the team lacks it; its extensions are signed under it and cost none. Increased
Memory Limit is asked for wherever it's safe: not for SideStore, AltStore or
StikStore, which register their own App IDs when they refresh themselves. A
free account can register 10 App IDs in 7 days.

### My apps

The apps siboot installed that are still on this iPhone, each with its icon,
version and how long it has left (amber within two days, red once expired).
**Refresh** on an app, or **Refresh all**, starts its days again: a new profile
when it's signed with the certificate siboot signs with, else signed and
installed again from the IPA siboot kept. It keeps its data. The list is read
again afterwards, so it shows the new days. It's Tools › Sideloaded apps' list,
cut to siboot's own apps, and read when the tab opens once the iPhone is paired.

### Tools

| Tool | |
|---|---|
| **Pairing** | The pairing: pair again, export it as a file, and write it into the apps that read one (SideStore, LiveContainer, Feather, StikDebug and the rest of SideInstaller's list). |
| **JIT** | Starts an app with the debugger attached, as StikDebug does, and serves the apps that ask for JIT the iOS 26 way. The first time it puts Apple's Developer Disk Image on the iPhone (asked first). |
| **Certificates** | The account's development certificates: revoke one, export siboot's as a .p12, or **Use SideStore's certificate**, so on a free account siboot and SideStore stop revoking each other's. |
| **Entitlements** | Asks Apple for the capabilities a free account can have, App ID by App ID (memory ones first). |
| **Sideloaded apps** | Every sideloaded app with when it expires, siboot's or not. **Refresh** (siboot's apps) works as on My apps; **Delete** removes an app. |
| **Sources** | FrizzleM's source and the ones added (SideStore's, AltStore's and LiveContainer's are a tap away): their apps, with descriptions, screenshots and versions. **Get** downloads one, checks its SHA-256, and puts it on the Install tab. Updates to apps siboot installed are counted on the tile. |

Side by Side and Location spoofing stay in SideInstaller.

### Settings and About

Settings: the Apple Account and team (sign out, change the team), the anisette
server (Auto, one of the list, or your own), the iPhone (LocalDevVPN, Developer
Mode, forget the pairing), the IPAs siboot keeps (delete them), the activity
log (show, copy), **Check for updates** and **Quit siboot**. About: what siboot
is, its version, and who it thanks.

### The terminal

The terminal keeps short lines (34 columns, the smallest iPhone upright in
rootshell's 13 pt font): the first-start list, the link to the page, and how to
quit. A program in rootshell can't read keys without stopping everything else,
so the app is the page.

### How the page is kept to this iPhone, and to itself

([`src/web.rs`](src/web.rs))

- Every path starts with 128 random bits, kept from run to run so a page left
  open finds siboot again. Any app on the iPhone, and any website open in
  Safari, can reach a loopback port, but none can guess them.
- rootshell's listener takes connections on every address the iPhone has, so
  the Host header must name the loopback and the port: nothing on the Wi-Fi
  gets in, and no DNS rebinding.
- What's tapped is POSTed as JSON, from the page's own origin when Safari names
  one, so a form on another site can't send it. The one link others open is the
  one SideStore opens with its certificate: it only starts a check, and nothing
  changes until you say yes.
- The page loads no script from anywhere else, can't be framed, and sends no
  referrer: its address carries the key. Pictures may come from the sources'
  own https addresses (their apps' icons and screenshots).
- Everything it shows from siboot is set as text, never as markup.
- An answer goes to the question that asked for it and no further: the
  password is never sent back to the page, and the log never holds an email,
  a password or a code.

## How it runs in rootshell

rootshell runs WASI Preview 1 programs in a hidden web view and lends them its
sockets and TLS (Network.framework). Such a program gets one thread, no `poll`,
no processes, and blocks in every socket call; answers come back through one
64 KB slot. The Linux siboot (tokio, reqwest, idevice, isideload) can't run
there, so this one is BariStore's way of running in rootshell, with BariStore's
code for it ([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md), MIT): its runtime
on the one thread (`src/rt`), rootshell's socket calls (`src/rootshell`), HTTP
(`src/http.rs`), the pairing host and its mDNS announcement (`src/pairing`,
`src/mdns.rs`), the tunnel, TCP stack and device services, JIT included
(`src/device`), Apple sign-in and the developer portal (`src/apple`), code
signing (`src/sign`) and sources (`src/sources.rs`). siboot's own are the app
(`src/app.rs`: its state, the install's steps, the tools), what SideInstaller
does for each app (`src/catalog.rs` downloads, `src/install.rs` signs and
installs, `src/handoff.rs` hands over), the page (`src/web.rs`,
`src/web.html`, SideInstaller's art in `assets/art`), the update
(`src/update.rs`) and the commands (`src/main.rs`).

### Pairing in rootshell

iOS 27 lists a host under Settings › Privacy & Security › Developer Mode › "Pair
with …" when it advertises `_remotepairing-pairable-host._tcp`, and then dials
it to pair. An app may only advertise the Bonjour types its Info.plist declares,
unless it has Apple's multicast entitlement, which lets it send mDNS itself.
rootshell has it, so siboot sends the announcement itself: PTR, SRV, TXT and an
A record for this iPhone's Wi-Fi address, which a program can't ask rootshell
for: the `siboot` command saves `ifconfig`'s output just before it starts
siboot. The announcement goes out again every 20 s while siboot waits, and is
withdrawn when it's done or cancelled. The code is made when Settings asks for
it, posted as a notification (OSC 777, which rootshell posts in the background
with Terminal Notifications on) and shown on the page; a mistyped code means a
new one at the next try, three tries in all.

### Where GitHub is blocked

iOS runs one VPN at a time, and from the first step on it has to be
LocalDevVPN. Where GitHub is blocked (mainland China, Iran), it's reached only
through another VPN. So while LocalDevVPN isn't on yet, Install gets the app
first, over whatever VPN is on, then asks to connect LocalDevVPN. siboot keeps
each download: when GitHub can't be reached, it installs the copy it kept.
A custom IPA from Files needs no download at all, and the install line itself
falls back to jsDelivr.

## Building

```sh
rustup target add wasm32-wasip1
cargo build --release --target wasm32-wasip1
cp target/wasm32-wasip1/release/siboot.wasm bin/
shasum -a 256 bin/siboot.wasm   # into install.sh's SHA256
```

The program imports nothing but WASI, rootshell's `rootshell_socket_*` calls,
and two of them from `env` (`set_recv_timeout`, `bonjour_lookup`), so an older
rootshell still starts it and siboot says to update rootshell. The page and its
art are built in.

Pushing main publishes it: install.sh and `bin/siboot.wasm`
are read from it (its `BRANCH`), by the install line and by `siboot update`. raw.githubusercontent.com caches
each file for about 5 minutes and jsDelivr for 12 hours, so after a push, purge
both files on jsDelivr
(`https://purge.jsdelivr.net/gh/FrizzleM/siboot@main/rootshell/install.sh` and
`…/rootshell/bin/siboot.wasm`). A copy that doesn't match install.sh's SHA-256
is passed over for the next host.

## Tests

`cargo test` runs on a Mac; the TLS-PSK and .p12 tests start OpenSSL 3, so put
Homebrew's OpenSSL first (`PATH=/opt/homebrew/bin:$PATH cargo test`). The same
tests run as WebAssembly in rootshell's own worker
([`scripts/rootshell.mjs`](scripts/rootshell.mjs), BariStore's: it fetches
rootshell's `wasm-worker.js` at a fixed commit and answers its calls as
rootshell's brokers do), skipping those that start other programs or need the
network:

```sh
CARGO_TARGET_WASM32_WASIP1_RUNNER="node scripts/rootshell.mjs" cargo test --target wasm32-wasip1 -- \
  --test-threads=1 --skip openssl --skip csr_verifies --skip signature_in_one_pass \
  --skip redirects_chunks --skip a_lost_connection --skip signs_and_packs --skip opens_ours_and_openssls
```

The same worker runs siboot itself, its page at `http://127.0.0.1:<port>/<key>/`
(both in `~/.siboot/running` under `--root`):

```sh
SIBOOT_DEVICE=127.0.0.1:49152 node scripts/rootshell.mjs --root /tmp/rs target/wasm32-wasip1/release/siboot.wasm
```

`SIBOOT_DEVICE=host:port` points siboot at another address (127.0.0.1 passes
the LocalDevVPN check), `SIBOOT_HOME` moves `~/.siboot`, and an `ifconfig.txt`
in it stands in for the `siboot` command's. `src/pairing/fake_iphone.rs`
(siboot's, from the Open Minis build) plays the iPhone's side of pair-setup
against siboot's host. A debug build has
`siboot dev sign <in.ipa> <out.ipa> <cert.der> <key.pk8.der> <team>`, which
signs an IPA as an install does, with a stand-in profile, to check the
signatures off the iPhone.

## What's been tested

- **1.0.0** (November 2026), My apps, on a Mac: 81 tests natively and 70 as
  WebAssembly. Through rootshell's worker, with the page in a browser at iPhone
  size: the tab bar's four tabs; My apps unpaired (Go to Install); with a list of apps fed to the
  page, only siboot's shown, each with its art and days, the dot counting those
  that need refreshing; **Refresh** on one app reaching siboot and its answer
  shown at the top of the tab. Not run on an iPhone: reading its apps and
  refreshing one.
- **0.23.0** (November 2026), on a Mac: 80 tests natively and 69 as WebAssembly
  in rootshell's worker. Through that worker, with the page in a browser at
  iPhone size: every tab, Settings and its log; the app menu and the channels;
  Advanced showing GitHub's rate limit as an error; Sources reading
  FrizzleM's source, adding SideStore's, and **Get** downloading SideStore
  0.6.2 (28.9 MB, its SHA-256 checked) onto the Install tab as SideStore; an
  install up to the pairing step, its popups, the announcement (dropped by the
  worker) and **Cancel** withdrawing it; SideStore's certificate link with a
  test .p12, which started the check and its sign-in popup; typing in a popup
  while the page refreshes. A fake iPhone paired with siboot's host.
- **Not yet run on an iPhone**: rootshell's real runtime, Safari and Location
  Diary Mode, the announcement in Settings, sign-in with an Apple Account,
  signing and installing each app, the hand-overs, refreshes, JIT,
  entitlements, and SideStore sending its certificate. BariStore runs the same
  engine in rootshell; SideInstaller runs the same rules on iPhones.
