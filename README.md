<div align="center">

<img src="rootshell/assets/art/SibootLogo.png" alt="siboot" width="120" />

# siboot

**SideInstaller from a terminal. Sideload straight from your iPhone. No PC, no certificate.**

[![Install](https://img.shields.io/badge/Install-siboot-2ea44f?style=for-the-badge)](#how-to-use-it)
[![Version](https://img.shields.io/badge/version-1.0.0-2669ed?style=for-the-badge)](rootshell#whats-been-tested)
[![Platform](https://img.shields.io/badge/platform-iOS%2027%2B-lightgrey?style=for-the-badge&logo=apple)](#requirements)
[![Runs in](https://img.shields.io/badge/runs%20in-rootshell-orange?style=for-the-badge)](https://apps.apple.com/app/id6755794662)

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
first. On iOS 27 that something can be siboot.

siboot is SideInstaller's install engine as one small program that runs in
[rootshell](https://apps.apple.com/app/id6755794662), a free terminal on the App Store. It pairs the
iPhone with itself, signs the app with **your own Apple Account**, and installs it onto the iPhone
it's running on. No computer, no enterprise certificate, no other device.

It isn't only a bootstrapper. siboot opens as a page in Safari, drawn the way SideInstaller draws
itself, with SideInstaller's tools:

- **Install** SideInstaller, SideStore, LiveContainer + SideStore, Madeira, AltStore, or any IPA from
  Files or a link, each signed and set up exactly as SideInstaller sets it up.
- **My apps** shows what siboot installed and how many days each has left, and refreshes them.
- **Tools:** the pairing file (export it, or hand it to SideStore, LiveContainer, StikDebug and the
  rest), JIT, certificates, entitlements, every sideloaded app on the iPhone, and app sources.

And because it's open source, you don't have to take my word for any of it: everything it does is in
this repository.

## Requirements

- An iPhone or iPad on **iOS 27 or later**
- Wi-Fi
- [rootshell](https://apps.apple.com/app/id6755794662) and
  [LocalDevVPN](https://apps.apple.com/app/id6755608044), both free on the App Store
- Your Apple Account (a free one works; it's never stored)

## How to use it

1. **Turn on Developer Mode.** Settings › Privacy & Security › Developer Mode, then restart. Not
   there yet? It appears once siboot is waiting to pair, so turn it on then.
2. **Connect LocalDevVPN.** On Wi-Fi, open it and tap **Connect**.
3. **Set up rootshell.** In **Settings › General**, turn on **Location Diary Mode** (it keeps siboot
   running behind Safari) and **Terminal Notifications** (the pairing code comes as one). In
   **Settings › Terminal**, turn on **Open Links from Programs**. Tap **Allow** when it asks for the
   local network.
4. **Run siboot.** Paste this into rootshell and press Return:

   ```sh
   sh -c "$(curl -fsSL https://raw.githubusercontent.com/FrizzleM/siboot/main/rootshell/install.sh)"
   ```

   siboot opens its page in Safari. Pick an app on the Install tab and tap **Install**.
5. **Pair, the first time only.** Tap **Start pairing**, open **Settings › Privacy & Security ›
   Developer Mode**, scroll to the bottom, tap **Pair with siboot**, and enter your passcode and the
   6-digit code siboot shows. Then go back to Safari.
6. **Sign in.** Your Apple Account email, password and verification code. siboot keeps the sign-in
   Apple gives back, never the password.
7. **Trust it.** The first time, trust your Apple Account in **Settings › General › VPN & Device
   Management**.

A free account's apps last 7 days (**My apps** refreshes them); a paid team's last a year. Later, just
type `siboot` in rootshell. `siboot update` gets the newest build.

The full walkthrough, every tab, and how it works inside rootshell are in
[rootshell/README.md](rootshell#readme).

### Where GitHub is blocked

The install line falls back to jsDelivr when `raw.githubusercontent.com` doesn't answer. iOS runs one
VPN at a time, so siboot downloads the app first, over whatever VPN you have on, and only then asks
you to connect LocalDevVPN. It keeps each download, so later installs work even when GitHub can't be
reached. [Details](rootshell#where-github-is-blocked).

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
| iOS 27+ in rootshell | ✅ Yes |
| iOS 27+ in Open Minis | ⚠️ Discontinued: still works where Open Minis 1.16+ is installed, SideInstaller only ([`minis/`](minis#readme)) |
| iOS 26 and older | ❌ No: use [SideInstaller's other ways](https://github.com/FrizzleM/SideInstaller#compatibility) |

## Is siboot safe?

siboot is built the same way SideInstaller is: fully local and fully open source.

**Your Apple Account goes only to Apple.** The password is sent to Apple's sign-in and nowhere else,
and is never saved. siboot keeps only the sign-in token Apple gives back, and its log never holds an
email, a password or a code.

**No server, no analytics, no account.** There's nothing of mine between your iPhone and Apple.

**The page is yours alone.** It's served on the iPhone's loopback under a random 128-bit key, and
checks every request's host and origin, so neither another app, a website in Safari nor anything on
your Wi-Fi can drive it ([how](rootshell#how-the-page-is-kept-to-this-iphone-and-to-itself)).

**Checked before it runs.** The install line checks `siboot.wasm` against the SHA-256 it carries, and
runs nothing that doesn't match.

> [!WARNING]
> All of the above is true of **this** repository and the builds published from it. It is **not** a
> guarantee for forks or copies found elsewhere, which can be changed to steal the Apple Account you
> type into them.

## Project layout

| Path | What's in it |
| :-- | :-- |
| `rootshell/` | siboot 1.0: one WebAssembly program for rootshell, its page, and `install.sh` |
| `minis/` | The first siboot, for Open Minis's Linux shell (discontinued) |
| `SideInstaller/` | [SideInstaller](https://github.com/FrizzleM/SideInstaller) as a submodule, pinned to one commit, for its vendored crates |

Pushing `main` publishes siboot: the install line and `siboot update` read `rootshell/install.sh` and
`rootshell/bin/siboot.wasm` straight from it. Building and testing are in
[rootshell/README.md](rootshell#building).

## Thanks

- [BariStore](https://github.com/barismd/BariStore): the rootshell engine siboot runs on (MIT,
  [notices](rootshell/THIRD_PARTY_NOTICES.md))
- [idevice](https://github.com/jkcoxson/idevice): device protocols (MIT)
- [StikDebug](https://github.com/StephenDev0/StikDebug): JIT
- SideStore, LiveContainer, AltStore and Madeira: the apps siboot installs
- rootshell: the terminal siboot runs in

<div align="center">

**siboot by [FrizzleM](https://github.com/FrizzleM)**

</div>
