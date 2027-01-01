# siboot's release notes

About › Release notes shows them, newest first.

## 2.7.0 (work in progress)

- **Sources has a tab of its own**, between Tools and About, instead of a tile in Tools. The number of updates shows
  on the tab.
- **Developer portal has an icon** in Settings, in the main color.
- **Side by Side's icon takes the main color** picked in Settings. It stayed blue.
- JIT's icon no longer turns purple when the main color is white or grey.

Most of the rest comes from [BariStore](https://github.com/barismd/BariStore), which had it first.

- **Apple TV** (Tools): pair with an Apple TV on the same Wi-Fi, install apps made for tvOS on it and refresh them.
  `siboot refresh tv` does the refresh from a Shortcut.
- **Apple Watch apps.** With **Install on Apple Watch** on, under Customize, an app's Watch app goes to the Watch paired
  with this iPhone, and refreshes keep it going. It needs App IDs of its own.
- **An app can take over an App ID no app uses any more.** A free Apple ID gets 10 App IDs a week, and deleting an app
  gives none back. When none is left, siboot offers those of apps that are gone. You can also pick one under Customize.
  Updates and refreshes keep it.
- **Developer portal and Entitlements say which app uses each App ID**, and which are free.
- **An App ID for each extension**, for the few apps iOS refuses without. siboot offers it then, and Customize has a
  switch for it.
- **Update all**, in My apps and Sources, installs every update your sources have in one go.
- **Install in LiveContainer**, for an app of a source or your own IPA. It takes no App ID there, and isn't one of a free
  Apple ID's three apps.
- **LiveContainer2 and LiveContainer3.** Customize installs LiveContainer as a second and a third copy that share its
  apps, so two of them can be open at once.
- **Home Screen icons that open an app with JIT**, from Tools › JIT.
- **Your own JIT scripts**: Tools › JIT takes .js files made for StikDebug, and so does `siboot openjit`. A script set in
  LiveContainer for an app inside it is used too.
- **Sources shows its sources' news**, and can import and export the list, put it in another order, and leave a source out
  for a while.
- **Links** can add a source to siboot, get an IPA or open an app's page. siboot asks before it adds or downloads anything.
- **Settings › Proxy**, HTTP or SOCKS5, for a network that blocks Apple or GitHub.
- **Dutch, Russian, Arabic and Traditional Chinese.**
- **Sign again**, on an app's page, for one that doesn't open any more. Its data stays.
- **An app keeps all of its app groups.** One group took their place, so an app that shares data through several, or looks
  for its own, didn't find it.
- **A refresh downloads an app's IPA again when it's gone**, from a source that still has that version.
- **Old provisioning profiles are removed** once a newer one does their work. Dozens of them make Settings › General ›
  VPN & Device Management slow to open.

### Fixed

- **A long install no longer looks failed when it worked.** iOS checks now and then that the connection is alive. siboot
  didn't answer, so iOS hung up after about 30 seconds. siboot answers now, and when iOS's last word gets lost it looks
  whether the app is there, with Side by Side on their iPhone. It looks for longer the bigger the app is: an iPhone 11 Pro
  took 83 seconds to install 200 MB. Thanks to [gablilli](https://github.com/gablilli) (#30), who measured it.
- **An install iOS refuses because its provisioning profile is banned (0xe8008024) says so**, and to use another Apple ID
  or, with a certificate of your own, to import another. It said to try again, or offered to spend more App IDs on the
  app's extensions. Also by gablilli (#30).
- **SideStore's own sign-in no longer stops at one busy server.** The SideStore in LiveContainer's nightlies since 29
  December moves on to another anisette server by itself, unless Auto Rotation is off, and siboot turned it off. In
  those builds it now stays on, and installing one again turns it back on. Found by
  [Maotechh](https://github.com/Maotechh) for SideInstaller.
- **siboot's sign-in has three more servers to fall back on**: ani.sidestore.io, .app and .zip, which have moved to
  Apple's Mac library. They're often busy, so siboot tries them after iLoader's, StikStore's and jkcoxson's.
- IPAs with a library whose old signature is damaged, with an old library's 32-bit code, or with a Java file in them are
  signed now. siboot refused them.
- A refresh looks at the app first. If another tool installed it again since, siboot signs it anew; a new profile alone
  left it unable to open.
- **An install iOS refuses for its certificate (0xe8008018) says so**, and siboot offers to revoke the certificate and
  make a new one. With a certificate of your own, it says to import another. It only said to try again.
- A certificate that has run out or was revoked is no longer picked to sign with when Apple still lists it. Of several
  that would do, siboot takes the one that lasts longest.
- **Sound effects play.** They never did: siboot refused its own page's requests for them, as WebKit didn't say they
  came from that page. Its page's word that another app came in front was refused too, so siboot could say that an app
  it opened hadn't.
- **Sound effects can play in Silent Mode too**: Settings › Sounds has a switch, and says when Silent Mode is why
  nothing plays. They play at the volume of media then, over your music. siboot also stays quiet when iOS doesn't tell
  it whether Silent Mode is on.
- In the nine languages besides English, a route's stops were numbered with the verb "stop", and in four "None" said
  "Deselect" where it's a value.

## 2.6.2 (January 2027)

- **Sign-in gets past Apple's error -20970**, "Your account information was entered incorrectly". Since 1 January Apple
  refuses the serial number siboot 2.6.1 signed in with, whatever the address. siboot now uses another, as iLoader
  2.4.9 does. Apple may ask for a verification code again.
- SideStore gets the new number too. If its own sign-in stops at -20970, install it again with siboot, or give it a
  pairing file under Pairing.
- If you typed `C02000000000` yourself in Settings › Anisette server › Client config, reset it there.

## 2.6.1 (December 2026)

- **Sign-in gets past Apple's error -29004 in seconds.** Apple turns down most new anisette identities made without a
  serial number, so siboot now makes them with one, as SideInstaller 2.7.3 does. If you're signed in, you stay signed in.
- A new SideStore that siboot installs gets the same serial number, so its own sign-in shouldn't stop there either.

## 2.6.0 (December 2026)

- **Customize an app before it's signed**: its name, icon, version and identifier, files shared in the Files app, older
  iOS versions allowed, extensions left out, and tweaks (`.dylib`, `.deb` or a zipped `.framework`) put into it. What
  you chose is applied again when siboot signs the app for a refresh.
- **Sign with a certificate of your own**: a `.p12` and its `.mobileprovision`, or an order from sideinstaller.net.
- **Location spoofing** (Tools › Location): set this iPhone's location from a map, a search or a saved place, play a GPX,
  KML or GeoJSON route, or plan one to drive at each street's speed limit, cycle or walk. It needs the Developer Disk
  Image, as JIT does.
- **Side by Side** (Tools): install SideInstaller, SideStore, LiveContainer, AltStore or an IPA on someone else's iPhone,
  on the same Wi-Fi network.
- **Ten languages**: English, Spanish, Italian, French, Portuguese (Brazil), Turkish, Vietnamese, Simplified Chinese,
  Japanese and Korean. siboot goes by the iPhone's, or the one picked in Settings.
- **Installs and tools go on** when you open another app or lock the iPhone.
- **More commands for Shortcuts**: `siboot install`, `apps`, `location`, `places`, `route`, `pairing`, `devmode` and
  `loopback`.
- **Several Apple IDs**: add more in Settings and pick the one to sign with. A refresh uses the one that signed each app.
- **Settings › Developer portal**: your team's App IDs, provisioning profiles, app groups, devices and certificates.
- **Sources** marks what's installed and what has an update, shows an app's screenshots and what's new, and keeps a
  source's apps when it can't be fetched.
- **Sideloaded apps** shows each app's provisioning profile, and the ones no app uses.
- **JIT** shows the app it's on for, how much memory it was given, and a button that quits it.
- Downloads that drop go on from where they stopped.
- **Report a problem** opens an issue on GitHub with the log filled in, without names, addresses or identifiers.
- Release notes in About, and a note on Install when a newer siboot is out.
- siboot's page is full screen in a-Shell.
- `siboot refresh` works from a Shortcut's Execute Long Command, with its progress.
- The anisette server's client config can be read from the server, changed, imported and exported.
- Device IP in Settings, for a LocalDevVPN whose addresses were changed.
- Sound effects, which Silent Mode mutes and Settings turns off.

### Fixed

- Starting could take 20 seconds when a name lookup was slow.
- Closing a finished message also closed the last install's remaining steps.
- Links in an IPA that lead out of the app are left out of what's signed.
- A certificate's long name no longer runs under its button.

## 2.5.0 (December 2026)

- **No VPN needed** with a pairing file made on a computer that holds a lockdown record. Loopback is then the backup.
- Sign-in gets past Apple's errors -20970 and -29004, and says why Apple couldn't be reached.
- Pairing takes five tries for the code, works on a Wi-Fi with IPv6 alone, and says what to do when no port answers.
- The pairing file is written into every copy of an app.
- **Pause to switch VPNs**, for where Apple is only reached through another VPN.
- An app made for a newer iOS is stopped before it's signed, and Cancel ends a download at once.
- Import a certificate made on another device.
- Sources lists the versions your iOS runs.
- A search in JIT, and siboot's colors in Settings.

### Fixed

- iOS 27.3 was read as 28.3.
- A disk image cut short was kept as if it were whole.

## 2.4.0 (December 2026)

- **iOS 17 to 26**: siboot connects with a pairing file made on a computer.
- JIT serves apps as StikDebug does, with a script for each app, and turns it on for apps inside LiveContainer.
- JIT works below iOS 26.4, with Xcode's personalized disk image.
- SideInstaller is handed the certificate it was signed with.

## 2.3.0 (December 2026)

- **Loopback through WireGuard**, now that LocalDevVPN is gone from the App Store.

## 2.2.0 (December 2026)

- **Mobile Data Mode** (beta), for when there's no Wi-Fi around.

## 2.1.1 (December 2026)

- SideStore's certificate opens when SideStore wrote it with an empty password.
- JIT's disk image comes from jsDelivr when GitHub doesn't answer.

## 2.1.0 (December 2026)

- **`siboot refresh`**, for a Shortcut that refreshes your apps.
- Pairing goes on after iOS stopped a-Shell, and lists what to check when “Pair with siboot” doesn't show.
- An IPA's Apple Watch app, and what macOS adds to IPAs, are left out of signing.

## 2.0.1 (December 2026)

- Signing in with a code Apple sends by text message or call works.
- siboot runs in a-Shell mini too.

## 2.0.0 (December 2026)

- siboot runs in a-Shell.
