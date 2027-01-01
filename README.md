<div align="center">

<img src="ashell/siboot/assets/SibootLogo.png" alt="siboot" width="120" />

# siboot

**SideInstaller from a terminal. Sideload straight from your iPhone. No PC, no certificate.**

[![Install](https://img.shields.io/badge/Install-siboot-2ea44f?style=for-the-badge)](#how-to-use-it)
[![Version](https://img.shields.io/badge/version-2.6.2-2669ed?style=for-the-badge)](ashell#whats-been-tested)
[![Platform](https://img.shields.io/badge/platform-iOS%2027%2B-lightgrey?style=for-the-badge&logo=apple)](#requirements)
[![Runs in](https://img.shields.io/badge/runs%20in-a--Shell-orange?style=for-the-badge)](https://apps.apple.com/app/id1473805438)

</div>

---

> [!CAUTION]
> **Only run siboot from the official source.**
>
> siboot asks for your Apple Account email and password. Anyone can fork this code, add a line that
> uploads them to their own server, and pass it around under the same name and the same install line
> with a different address in it.
>
> The **only** places I publish siboot are:
> - **Repository:** https://github.com/FrizzleM/siboot
> - **Install line:** the one [below](#how-to-use-it), which downloads from `raw.githubusercontent.com/FrizzleM/siboot`
>   (or jsDelivr's copy of it, `@FrizzleM/siboot`)
>
> Don't paste a siboot line from any other site, Telegram channel, Discord server or video description,
> however official it looks. If the address in it isn't `FrizzleM/siboot`, it isn't siboot.

---

## What it is

[SideInstaller](https://github.com/FrizzleM/SideInstaller) installs SideStore and LiveContainer on an
iPhone without a PC. But SideInstaller is itself a sideloaded app, so something has to install it
first. On iOS 27 that something can be siboot, and on iOS 17 to 26 too, with a pairing file made on a
computer.

siboot is SideInstaller's install engine as one small program that runs in
[a-Shell](https://apps.apple.com/app/id1473805438) or [a-Shell mini](https://apps.apple.com/app/id1543537943), free terminals on the App Store. It pairs the
iPhone with itself, signs the app with **your own Apple Account**, and installs it onto the iPhone
it's running on. No computer, no enterprise certificate, no other device.

It isn't only a bootstrapper. siboot opens full screen, drawn the way SideInstaller draws itself, with
SideInstaller's tools:

- **Install** SideInstaller, SideStore, LiveContainer + SideStore, Madeira, AltStore, or any IPA from
  Files or a link, each signed and set up exactly as SideInstaller sets it up.
  [Customize](ashell#customize) changes an app first: its name, icon and version, tweaks added, parts
  left out, its [Apple Watch app](ashell#apple-watch) sent along. With all 10 App IDs used, an app can
  [take over one](ashell#app-ids) no app uses any more. Other apps can go
  [straight into LiveContainer](ashell#livecontainer).
- **My apps** shows what siboot installed and how many days each has left, refreshes them and updates
  them; `siboot refresh` does the refresh from a Shortcut ([how](ashell#refreshing-from-shortcuts)).
- **Tools:** the pairing file (export it, or hand it to SideStore, LiveContainer, StikDebug and the
  rest), [JIT](ashell#jit) with Home Screen icons, [the iPhone's location](ashell#location), installs on
  [someone else's iPhone](ashell#side-by-side) or [an Apple TV](ashell#apple-tv), certificates
  ([one for two devices](ashell#one-certificate-on-two-devices), too), entitlements, and every
  sideloaded app on the iPhone.
- **Sources** lists the apps of [the sources you add](ashell#sources), with the versions your iOS runs,
  and their news.
- **Settings:** [several Apple IDs](ashell#several-apple-ids) or
  [your own certificate](ashell#signing-with-your-own-certificate) to sign with, your team in
  [Apple's developer portal](ashell#developer-portal) (App IDs, provisioning profiles, app groups,
  devices), the anisette server and what siboot tells Apple about its device, [a proxy](ashell#proxy),
  siboot's colors, its language (fourteen of them) and sounds, and a problem report that fills in a
  GitHub issue.
- **Shortcuts:** what the tools do, as [commands](ashell#other-commands-in-a-shortcut), and
  [links](ashell#links) that add a source or get an IPA.

And because it's open source, you don't have to take my word for any of it: everything it does is in
this repository.

## Requirements

- An iPhone or iPad on **iOS 27 or later**, or on iOS 17 to 26 with a pairing file made on a computer
  ([how](ashell#below-ios-27-a-pairing-file-from-a-computer))
- Wi-Fi
- [a-Shell](https://apps.apple.com/app/id1473805438) or [a-Shell mini](https://apps.apple.com/app/id1543537943), free
  on the App Store
- [WireGuard](https://apps.apple.com/app/id1441195209), free too, for siboot's connection to the iPhone. Only a
  pairing file with a lockdown record, which a computer makes, connects
  [without it](ashell#with-no-vpn-a-pairing-file-with-a-lockdown-record). LocalDevVPN was taken down
  from the App Store; where it's still installed, it works too (and so does
  [Mobile Data Mode, beta](ashell#mobile-data-mode-beta), which WireGuard can't do)
- Your Apple Account (a free one works; it's never stored)

## How to use it

1. **Turn on Developer Mode.** Settings › Privacy & Security › Developer Mode, then restart. Not
   there yet? It appears once siboot is waiting to pair, so turn it on then.
2. **Turn on Loopback in WireGuard.** On Wi-Fi. siboot shows how when it's off: **Save Loopback.conf**
   puts the tunnel in Files, and WireGuard imports it (+, Create from file or archive). Or get
   Loopback.conf from [sideinstaller.net/loopback](https://sideinstaller.net/loopback). siboot answers
   WireGuard itself, so the tunnel carries only while siboot runs.
   [How it works](ashell#loopback-wireguard). Have a pairing file from a computer (iLoader: **Manage Pairing
   File › Export**)? Skip this and step 4: import it in siboot under Tools › Pairing, and siboot connects
   [with no VPN](ashell#with-no-vpn-a-pairing-file-with-a-lockdown-record), over Wi-Fi or Personal Hotspot.
3. **Run siboot.** Paste this into a-Shell (or a-Shell mini) and press Return:

   ```sh
   curl -fsSL https://raw.githubusercontent.com/FrizzleM/siboot/main/ashell/install.sh | sh
   ```

   It installs siboot and opens it, full screen. Tap **Allow** when a-Shell asks for the local network.
   Pick an app on the Install tab and tap **Install**.
4. **Pair, the first time only.** Tap **Start pairing**: a Picture in Picture keeps siboot running
   while you're in Settings, and shows the code. Open **Settings › Privacy & Security › Developer
   Mode**, scroll to the bottom, tap **Pair with siboot**, and enter your passcode and the 6-digit
   code. Then go back to a-Shell.
5. **Sign in.** Your Apple Account email, password and verification code. siboot keeps the sign-in
   Apple gives back, never the password.
6. **Trust it.** The first time, trust your Apple Account in **Settings › General › VPN & Device
   Management**.

You can leave a-Shell while siboot installs, or lock the iPhone, but don't close it. A free account's
apps last 7 days (**My apps** refreshes them); a paid team's last a year. Later, just type `siboot` in
a-Shell. `siboot update` gets the newest build.

The full walkthrough, every tab, and how it works inside a-Shell are in
[ashell/README.md](ashell#readme).

### Where GitHub is blocked

The install line falls back to jsDelivr when `raw.githubusercontent.com` doesn't answer. iOS runs one
VPN at a time, so siboot downloads the app first, over whatever VPN you have on, and only then asks
you to turn on Loopback (with a pairing file that needs no VPN, yours stays on). Where Apple is only
reached through your VPN too, **Pause to switch VPNs** in Settings waits for you to switch. siboot
keeps each download, so later installs work even when GitHub can't be reached.
[Details](ashell#where-github-is-blocked).

## What it installs

| App | From | Handed over after the install |
| --- | --- | --- |
| SideInstaller | its latest GitHub release | the pairing file |
| SideStore | GitHub, stable or nightly | the pairing file, anisette server and certificate, so it refreshes itself |
| LiveContainer + SideStore | GitHub, stable or nightly | the same, plus LiveContainer's certificate link |
| Madeira | its releases, or its newest build of main | the pairing file and signing account |
| AltStore | apps.altstore.io, for this iOS | the pairing file |
| Any IPA | Files or a link | as above, when it's one of these |

## Compatibility

| | Is it compatible? |
| --- | --- |
| iOS 27+ in a-Shell or a-Shell mini | ✅ Yes |
| iOS 27+ in rootshell | ❌ No longer: rootshell 1.0.17 took WebAssembly out, which siboot 1.0 ran on ([`rootshell/`](rootshell#readme), discontinued) |
| iOS 27+ in Open Minis | ⚠️ Discontinued: still works where Open Minis 1.16+ is installed, SideInstaller only ([`minis/`](minis#readme)) |
| iOS 17–26 in a-Shell or a-Shell mini | ⚠️ With a pairing file made on a computer (iLoader, idevice_pair, jitterbugpair, or StikDebug's or SideStore's), imported in siboot ([how](ashell#below-ios-27-a-pairing-file-from-a-computer)); not yet run on an iPhone |
| iOS 16 and older | ❌ No: use [SideInstaller's other ways](https://github.com/FrizzleM/SideInstaller#compatibility) |

## Is siboot safe?

siboot is built the same way SideInstaller is: fully local and fully open source.

**Your Apple Account goes only to Apple.** The password is sent to Apple's sign-in and nowhere else,
and is never saved. siboot keeps only the sign-in token Apple gives back, and its log never holds an
email, a password or a code.

**No server, no analytics, no account.** There's nothing of mine between your iPhone and Apple. Anyone else is
asked only for what they have: GitHub and your sources for apps, an anisette server for what a sign-in needs
(never your Apple Account), and free OpenStreetMap servers for the map in Tools › Location
([what they see](ashell#location)).

**The page is yours alone.** It's served on the iPhone's loopback under a random 128-bit key, and
checks every request's host and origin, so neither another app, a website in Safari nor anything on
your Wi-Fi can drive it ([how](ashell#how-the-page-is-kept-to-this-iphone-and-to-itself)).

**Checked before it runs.** The install line checks `siboot.zip` against the SHA-256 it carries, and
runs nothing that doesn't match. So does `siboot update`.

> [!WARNING]
> All of the above is true of **this** repository and the builds published from it. It is **not** a
> guarantee for forks or copies found elsewhere, which can be changed to steal the Apple Account you
> type into them.

## Project layout

| Path | What's in it |
| :-- | :-- |
| `ashell/` | siboot 2: a Python program for a-Shell and a-Shell mini, its page, and `install.sh` |
| `rootshell/` | siboot 1.0: one WebAssembly program for rootshell (discontinued: rootshell 1.0.17 took WebAssembly out) |
| `minis/` | The first siboot, for Open Minis's Linux shell (discontinued) |
| `SideInstaller/` | [SideInstaller](https://github.com/FrizzleM/SideInstaller) as a submodule, pinned to one commit, for its vendored crates |

Pushing `main` publishes siboot: the install line and `siboot update` read `ashell/install.sh` and
`ashell/bin/siboot.zip` straight from it. Building and testing are in
[ashell/README.md](ashell#building).

## Thanks

- [BariStore](https://github.com/barismd/BariStore): the a-Shell engine siboot runs on, and the
  rootshell one before it (MIT, [notices](ashell/THIRD_PARTY_NOTICES.md))
- [idevice](https://github.com/jkcoxson/idevice): device protocols (MIT)
- [ldprobe](https://github.com/zhosix/ldprobe): the finding behind the connection with no VPN (no code of it is used)
- [StikDebug](https://github.com/StephenDev0/StikDebug): JIT
- SideStore, LiveContainer, AltStore and Madeira: the apps siboot installs
- [a-Shell](https://github.com/holzschu/a-shell): the terminal siboot runs in

<div align="center">

**siboot by [FrizzleM](https://github.com/FrizzleM)**

</div>
