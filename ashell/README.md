# siboot for a-Shell

SideInstaller, from a terminal. siboot installs SideInstaller, SideStore,
LiveContainer + SideStore, Madeira, AltStore or any IPA onto the iPhone it
runs on, signed with your own Apple Account, from
[a-Shell](https://apps.apple.com/app/id1473805438) or
[a-Shell mini](https://apps.apple.com/app/id1543537943) (free, App Store): no
computer, no certificate, no other app to pair with. It also has SideInstaller's
tools, in SideInstaller's design and its fourteen languages: sideloaded apps and
their refresh, pairing, JIT, the iPhone's location, installs on someone else's
iPhone or on an Apple TV, certificates, entitlements and sources.

It's a Python program that a-Shell's own Python runs, on
[BariStore](https://github.com/barismd/BariStore)'s engine for a-Shell
([below](#how-it-runs-in-a-shell)), and it shows its app full screen, over
a-Shell. The rootshell build ([`../rootshell`](../rootshell)) stopped
working when rootshell 1.0.17 took WebAssembly out, and Apple removed Open
Minis ([`../minis`](../minis)) from the App Store; both are kept, discontinued.

## Running it

Needs iOS 27 or later (iOS 17 to 26 with a pairing file made on a computer,
[below](#below-ios-27-a-pairing-file-from-a-computer)), Wi-Fi, and, from the App Store, a-Shell (or a-Shell
mini, much smaller) and [WireGuard](https://apps.apple.com/app/id1441195209)
for siboot's [Loopback](#loopback-wireguard). With a pairing file that holds a
lockdown record, which a computer makes, siboot connects
[with no VPN](#with-no-vpn-a-pairing-file-with-a-lockdown-record), over Wi-Fi or
Personal Hotspot, and WireGuard isn't needed. Before the first run:

1. **Developer Mode: On** (Settings › Privacy & Security › Developer Mode, then
   Restart). Not listed? It shows once siboot is waiting to pair, so turn it on
   then; the iPhone restarts, and the next run keeps the pairing.
2. **Loopback:** on Wi-Fi, turn it on in WireGuard. siboot shows how when
   it's off (Settings › iPhone › **Set up Loopback** too). LocalDevVPN, taken
   down from the App Store, still works where it's installed. Not needed with a
   lockdown pairing file.
3. **Local Network:** tap **Allow** when a-Shell asks. siboot asks before the
   first pairing, or the first connection with an imported file; turned down,
   it's under Settings › Privacy & Security › Local Network › a-Shell.

Then paste this line into a-Shell and press Return:

```sh
curl -fsSL https://raw.githubusercontent.com/FrizzleM/siboot/main/ashell/install.sh | sh
```

It installs siboot and opens it; later, type `siboot`. The first time, the
terminal shows the same list (press Return if it waits). Then siboot opens full
screen ([below](#the-app)). Pick the app on the Install tab and tap
**Install**.

The first install pairs this iPhone with siboot: tap **Start pairing**, and a
Picture in Picture appears: it keeps a-Shell running while you're in Settings,
and shows the code. Open Settings › Privacy & Security › Developer Mode, scroll
to the bottom, tap **Pair with siboot**, and enter your passcode, then the
6-digit code. Go back to a-Shell once Settings says it's paired; siboot keeps
the pairing and doesn't ask again. Below iOS 27 there's no "Pair with siboot":
import a pairing file instead ([below](#below-ios-27-a-pairing-file-from-a-computer)).
Then your Apple Account email, password and
verification code, and, if the account is on more than one developer team,
which team signs. siboot keeps the sign-in Apple gives back, never the
password, and asks again only once that runs out. After the first install,
trust your Apple Account in Settings › General › VPN & Device Management. A
free account's apps last 7 days (My apps refreshes them); a paid team's last a
year.

An install or a tool goes on when you open another app or lock the iPhone
([how](#when-you-leave-a-shell)). Closing a-Shell ends it. A task iOS cut short
all the same says so: run it again with a-Shell in front.

[`install.sh`](install.sh) downloads [`bin/siboot.zip`](bin) from this
repository (from jsDelivr where raw.githubusercontent.com is blocked), checks
it against the SHA-256 the script carries before anything in it runs, keeps it
in Documents/.siboot/app, puts the `siboot` command in Documents/bin, where
a-Shell finds commands, and starts it. The command runs the zip, which Python
imports from as it is.

| Command | |
|---|---|
| `siboot` | Opens siboot. Typed in another a-Shell window while siboot runs, it opens that one's page. |
| `siboot refresh` | Refreshes every app siboot installed (`siboot refresh <bundle ID>`: one of them) and answers in one line. With siboot open, that one refreshes; otherwise it refreshes in this window, without the page. For a Shortcut: [below](#refreshing-from-shortcuts). |
| `siboot refresh tv` | Refreshes the apps siboot installed on your [Apple TV](#apple-tv). |
| `siboot openjit <bundle ID> [script]` | Opens an app with JIT ([below](#jit)), as Tools › JIT does: through siboot when it runs, else here, serving the app until it lets go or quits. The bundle ID as **My apps** shows it, or as published. The script is `universal`, `legacy`, `geode`, `macios` or the name of one of your own. |
| `siboot openjit lc <identifier> [script]` | Opens an app inside LiveContainer with JIT, by the identifier Tools › JIT › **In LiveContainer** shows. |
| `siboot open …` | What siboot's [links](#links) run. |
| `siboot apps` | Lists the sideloaded apps and the days each has left, the first to expire on top. |
| `siboot install <app> [nightly]` | Installs `sidestore`, `livecontainer`, `madeira`, `altstore` or `sideinstaller`, as the Install tab does. |
| `siboot install <file or link>` | Installs an IPA. |
| `siboot location <place>` | Sets this iPhone's [location](#location) to a saved place, an address or coordinates (`45.46, 9.19`). `siboot location` says where it's set, and `siboot location reset` gives the iPhone its own back. |
| `siboot places` | Lists the saved places. `siboot places add <name> <place>` saves one, `siboot places remove <name>` deletes it. |
| `siboot route <file> [speed]` | Moves the iPhone along the way in a GPX, KML or GeoJSON file: `walk`, `cycle`, `drive`, or `recorded` for the file's own times. |
| `siboot route [from <place>] to <place> [walk, cycle or drive]` | Plans a route along streets and goes along it. `siboot route stop` ends any route, where it got to. |
| `siboot pairing save [folder]` | Saves the pairing file. `siboot pairing import <file>` imports one, and `siboot pairing apps` writes it into the apps that use it. |
| `siboot devmode` | Shows Developer Mode in Settings. |
| `siboot loopback` | Says whether Loopback is `on` or `off`. |
| `siboot update` | Puts the published build in place of this one (also: About › Check for updates, which starts siboot again into it; or the install line again). |
| `siboot log` | Prints siboot's log, to share when something goes wrong. |
| `siboot --version` | Its version. |

siboot runs until it's quit: Settings › **Quit siboot** closes it, and the
terminal is back. Where its page is in a-Shell's browser instead
([when](#how-it-runs-in-a-shell)), `quit` typed in its window or Ctrl-C does
too, and `refresh` typed there refreshes your apps, as **My apps** does.
Started from the install line, siboot gets no terminal input (the line is a
pipe).

### Refreshing from Shortcuts

A free Apple Account's apps last 7 days. `siboot refresh` renews every app
siboot installed, keeping its data, so a Shortcut can do it. In the Shortcuts
app (**My apps** › **refresh them every day** shows the same steps):

1. **Set VPN**: Connect, Loopback (WireGuard's tunnel). Not with a pairing file
   that [needs no VPN](#with-no-vpn-a-pairing-file-with-a-lockdown-record).
2. **Execute Long Command** (a-Shell, iOS 27): `siboot refresh`.
3. **Show Notification**, with its result.

Not **Execute Command**: Shortcuts gives that one 10 seconds, a-Shell's own
start among them, then stops it with "The operation took too long to complete.
Please try again." A refresh rarely fits, so siboot answers there after about 6
seconds and says what to use instead. Below iOS 27 there's no Execute Long
Command: use Execute Command with **Open the app to execute the commands?**
(under Show More) set to **Yes**. That opens a-Shell, so the iPhone has to be
unlocked, and a-Shell in front until siboot is done.

siboot answers in one line, "Refreshed SideStore, LiveContainer.", or why not.
Under Execute Long Command, Shortcuts shows meanwhile what it's doing. It waits
up to 8 seconds for the Loopback that Set VPN has just turned on. A
refresh needs what an install needs (Wi-Fi, Loopback, the pairing; Mobile
Data Mode needs the page, so on mobile data alone it says to join Wi-Fi). Most
apps get a new profile in seconds, once siboot has checked that it can stand in
for the one the app runs under: the same App ID, siboot's certificate, this
iPhone and every entitlement. Any other app is signed and installed again. What
only you can answer (a sign-in Apple asks for again, which team signs) stops
it, and it says so: open siboot and refresh from **My apps**. With siboot
already open, that one refreshes, and its page shows it.

An Apple TV's apps aren't among them. `siboot refresh tv`, as an action of its
own, does those.

To have it run by itself, make that Shortcut, then Shortcuts › Automation ›
New Automation: **Time of Day**, Daily (or **When Charger Is Connected**),
**Run Immediately**, then **Run Shortcut** with it. Once a day keeps 7-day apps
going.

### Other commands in a Shortcut

The rest of the commands do what SideInstaller's Shortcuts actions do
([`siboot/commands.py`](siboot/commands.py)), each with an answer the next
action can use. When siboot is open, that one does what's asked; otherwise it's
done without the page, as a refresh is, and a quick one fits in **Execute
Command**'s 10 seconds. Two need more:

- **`siboot install`** opens siboot, since an install asks what only its page
  can show (a password, which team signs). Use Execute Command with **Open the
  app to execute the commands?** set to **Yes**.
- **`siboot location`** and **`siboot route`** last only while siboot goes on
  telling the iPhone where it is. With the same switch on Yes, siboot opens and
  keeps at it. **Execute Long Command** works too, with no window: the location
  then stays until `siboot location reset`.

There's no command that turns Loopback on, since Shortcuts' own **Set VPN**
does. `siboot log` is what SideInstaller calls Get Activity Log.

### JIT

Tools › JIT starts an app under the debugger, from siboot X 2.3.0–2.9.0
(BariStore 1.3.3, iLoader X 1.6), and answers it as
[StikDebug](https://github.com/StephenDev0/StikDebug) does
([`siboot/device/jit.py`](siboot/device/jit.py)). On an iPhone without TXM
(most before iOS 26) attaching is all JIT takes: the app is let go at once. With
TXM, the app asks the debugger for executable memory while it runs, so siboot
keeps answering it, on a tunnel of its own, through the app's relaunches, with
a-Shell kept awake by silent audio while it does. Each app gets a script,
picked under its name: **Universal** (StikDebug's universal.js, `brk #0xf00d`:
apps made for iOS 26 and LiveContainer), **Legacy** (legacy.js, `brk #0x69`:
UTM and older emulators), **Geode** or **maciOS**. **Auto** goes by
StikDebug's lists of apps, then by the requests found in the app's own code
(read once from the IPA siboot signed it from), then Universal. The pick is
kept; `siboot openjit APP script` overrides it once.

JIT needs the developer disk image. From iOS 26.4 that's the cryptex. On iOS
17 to 26.3 it's Xcode's personalized image (17 MB, from
doronz88/DeveloperDiskImage through jsDelivr), which the image mounter takes
with a ticket Apple's TSS signs for this iPhone's nonce, as idevice and
pymobiledevice3 mount it. siboot shows how much of it has arrived, and
**Cancel** stops it. On iOS 17 to 26, siboot reaches the iPhone with an
imported pairing file ([below](#below-ios-27-a-pairing-file-from-a-computer)).

**In LiveContainer** lists the apps inside LiveContainer (not its hidden or
locked ones, nor those it shares with LiveContainer2 and 3) and opens one with
JIT at once: LiveContainer starts under the debugger with the app as its
selected one, as LiveContainer's own JIT launch does, so no LiveContainer
screen comes in between. An app LiveContainer never ran gets its data
container first. For a Shortcut on the Home Screen: **Execute Command**
(a-Shell) with `siboot openjit lc` and the identifier shown there.

**Your own scripts** takes JIT scripts made for StikDebug (.js), to pick under an
app's name instead of the four above. siboot runs them in iOS's own
JavaScriptCore, with the functions StikDebug gives them
([`siboot/device/jsjit.py`](siboot/device/jsjit.py)). A script set in
LiveContainer for an app inside it is what **Auto** uses there.

**Add to the Home Screen**, under an app's name, makes an icon that opens the app
with JIT ([`siboot/home.py`](siboot/home.py)). iOS takes one only in a
configuration profile: tap **Allow** in Safari, then install the profile in
Settings. The icon opens a-Shell, where siboot turns JIT on and opens the app.
Deleting the icon removes it.

From eight apps on, either list can be searched, by name or bundle ID. While
siboot keeps JIT on for an app, a card at the top says so, with how much memory
the app was given and a button that quits it.

## The app

SideInstaller's tabs, drawn as SideInstaller draws them (its colours, its art,
its words), with the gear for Settings at the top. It fills the screen, over
a-Shell, and turns with the iPhone or iPad; the keyboard never covers what you
type in, and a swipe from the left edge goes back. The same page as the
rootshell build's ([`../rootshell/README.md`](../rootshell#the-app) has every
tab), with what a-Shell needs:

- A page opens no other app by itself, so **Open**, LiveContainer's
  certificate link and the links in About go through siboot, which hands them
  to iOS (a-Shell's `openurl`).
- What siboot exports (a pairing file, a certificate, a profile, the client
  config) goes to the share sheet. a-Shell's browser has none, so there it's
  saved in the Files app, On My iPhone › a-Shell › siboot. **Copy** in
  Settings › Log uses a-Shell's clipboard.
- **Pairing** and **Use SideStore's certificate** start a Picture in Picture
  from your tap, which keeps a-Shell running behind Settings (or SideStore and
  Safari) and shows the code or what to do next. If iOS closes it, the pairing
  popup offers it again.
- SideStore answers its certificate request by opening siboot's address in
  Safari: the page there says to go back to a-Shell, where siboot asks before
  it signs with that certificate. SideStore builds on AltSign write it with
  the empty password, whatever password they send (SideInstaller #130): siboot
  tries the one sent, then the empty one, then this Apple Account's
  certificate IDs, and reads the archives OpenSSL 1.x and LibreSSL write
  (Triple DES and RC2, which a-Shell's `cryptography` lacks).
- Back from the background, the page says **Reconnecting…** while siboot makes
  its listener again; after an update it reloads by itself.
- siboot looks for a newer build each time it starts. When there's one, the
  Install tab says so, with **Update** and **What's new**. About › **Release
  notes** shows [CHANGELOG.md](CHANGELOG.md).
- What a page reads by itself as it opens (the certificates, the apps on the
  iPhone) asks for nothing, and when it fails only the log says so: its button
  is there to load it.

Each app is signed as SideInstaller signs it, and handed what SideInstaller
hands it ([`siboot/install.py`](siboot/install.py),
[`siboot/handoff.py`](siboot/handoff.py)), as in the rootshell build. A custom
IPA, once installed, is kept under its own name, so a later refresh that signs
it again still has it. When it's gone all the same, siboot downloads it from a
source that still has that version. Signing leaves out an IPA's Apple Watch app
(installd refuses one that names the app's old identifier), unless it's
[wanted on the Watch](#apple-watch), and what macOS added to the IPA, `__MACOSX/`
and `._` (AppleDouble) files: Nightflix's newest IPA has one beside its app, and
the install failed on it.

An app made for a newer iOS than this iPhone's stops before anything is asked
or signed, and says which iOS it needs. When iOS refuses a fourth app (it
allows three signed with a free Apple Account), siboot says what counts,
expired apps too, and where to find one to delete. A download that breaks off
goes on from where it stopped. **Cancel** stops one at once, and an install that
stops leaves no signed copy behind. A finished one shows only what's left for you
to do, such as trusting your Apple Account the first time; with nothing left,
only the button that opens the app.

Tools › **Sideloaded apps** opens each app to its provisioning profile: when it
expires, its team and what it can use. **Sign again** there signs an app that
doesn't open any more, or that should get what you changed on its App ID, and
keeps its data. Profiles that no app on the iPhone runs on any more are listed
below. A refresh removes those a newer one replaced: iOS keeps each until it runs
out, and dozens of them make Settings › General › VPN & Device Management slow to
open.

**Update all**, in My apps and in Sources, installs every update your sources have,
one app after the other. Each keeps its data.

### When you leave a-Shell

iOS stops an app in the background unless it plays something. So from your tap on,
siboot plays silence for as long as an install or a tool runs
([`siboot/awake.py`](siboot/awake.py)), and it goes on behind another app or with
the iPhone locked. Other apps' sound plays on, and once siboot is done the silence
stops. JIT and a simulated location keep it for as long as they last. Pairing and
SideStore's certificate have their Picture in Picture instead, since there's a
code or a next step to show.

### Customize

**Customize**, under the app on the Install tab, changes it before it's signed, as
in SideInstaller 2.6.0 ([`siboot/customize.py`](siboot/customize.py)):

- **The app**: its icon, name, version and identifier. Another identifier
  installs a second copy with its own data, which takes one more of a free Apple
  Account's App IDs.
- **Tweaks**: `.dylib` and `.deb` files, or a `.framework` in a `.zip`, loaded in
  the order you put them ([`siboot/tweaks.py`](siboot/tweaks.py)). For those that
  hook with Substrate siboot adds [ElleKit](THIRD_PARTY_NOTICES.md#ellekit), and
  the jailbreak paths they look at are pointed inside the app.
- **Frameworks and extensions**, and the **Libraries it loads**: each can be left
  out. That's also how to take out a tweak someone put into an IPA.
- **Entitlements** from a file, signed in on top of those the profile gives.
- **Properties**: light or dark, the oldest iOS it takes, Liquid Glass, its files
  shown in Files, ProMotion, Game Mode, iPad full screen, and its URL schemes
  removed.

siboot keeps the choices with the app, so its next version is signed the same way,
and keeps what each installed app was signed with, so a refresh gives the same app
back.

### App IDs

Every app is signed under an App ID, and a free Apple Account gets 10 of them a
week. Deleting an app gives none back until its App ID expires, so an install can
find none left with only three apps on the iPhone. siboot then lists the App IDs
of apps that are gone, to give one of them to the new app; **Customize › App ID**
picks one before an install. The app is installed under that App ID's bundle ID, so
iOS takes it for another app than a copy installed the usual way. siboot remembers
which app it really is, and its updates and refreshes keep the App ID
([`siboot/install.py`](siboot/install.py)). Developer portal and Entitlements say
which app uses each App ID, and which are free. SideStore and AltStore can't take
one: they'd register their own at their next refresh.

An app's extensions share its App ID. iOS refuses a few apps signed that way, and
siboot then offers an App ID for each extension; Customize has a switch for it.

An app keeps every app group it was made with, each with your team's ID after it.

### Apple Watch

With **Customize › Install on Apple Watch** on, an app's Watch app goes to the
Watch paired with this iPhone ([`siboot/device/watch.py`](siboot/device/watch.py)).
watchOS turns down a free team's Watch app when the iPhone hands it over, so siboot
sends it to the Watch's own installer, as BariStore and WatchBridge do. The Watch
has to be unlocked and near, and asks once whether to trust siboot. The Watch app
takes App IDs of its own, one for itself and one for each of its extensions, and on
a free Apple Account it lasts 7 days. watchOS takes no new profile without the app,
so a refresh signs and sends it again when it has less than 4 days left.

### Apple TV

Tools › **Apple TV** installs apps made for tvOS on an Apple TV on the same Wi-Fi
([`siboot/appletv.py`](siboot/appletv.py)):

1. On the Apple TV, open Settings › Remotes and Devices › Remote App and Devices,
   and stay on that page.
2. In siboot tap **Pair**, and type the code the Apple TV shows.
3. Choose a tvOS `.ipa` and tap **Install**.

siboot talks to the Apple TV directly, with no VPN in between. The apps are signed
with your Apple Account, count towards its App IDs, and last 7 days on a free one.
**My apps** shows how long they have left; refresh them on Tools › Apple TV, or
with `siboot refresh tv` in a Shortcut, with the Apple TV on.

### LiveContainer

With LiveContainer on the iPhone, **Install in LiveContainer** puts an app into it
instead: your own `.ipa` on the Install tab, or a source's app. LiveContainer
downloads it from siboot ([`siboot/share.py`](siboot/share.py)). It takes no App ID
there, and isn't one of the three apps iOS allows on a free Apple Account.

**Customize › Install as** makes LiveContainer2 or LiveContainer3 from
LiveContainer's IPA: extra copies that open the apps you convert to shared apps in
LiveContainer, so two of those can be open at once. Install LiveContainer itself
first. Each copy counts as one of the three apps.

### Signing with your own certificate

Settings › **Signing** says what installs sign with: your Apple Account, or a
certificate you import, a `.p12` with its `.mobileprovision` (a paid developer
account's or an enterprise one), or one bought on sideinstaller.net, by the link
to its order ([`siboot/owncert.py`](siboot/owncert.py)). siboot refuses a pair iOS
wouldn't install anything with (the profile is for another certificate or for the
App Store alone, or either has expired) and says when this iPhone isn't in the
profile. It then signs without asking Apple anything: no sign-in, and no App ID to
register. An app lasts until the certificate or its profile runs out, and a refresh
signs it with the same one. The `.p12`'s password is used once and not kept.

### Several Apple IDs

Settings › **Add an Apple ID** keeps more than one signed in
([`siboot/apple/accounts.py`](siboot/apple/accounts.py)), each with its own key,
certificate and identity. Installs and the tools use the one with the check mark;
a refresh uses the one that signed the app.

### One certificate on two devices

Tools › Certificates › **Import certificate** takes the .p12 that SideInstaller
or siboot exported on another iPhone or iPad (**Export**), with its password if
it has one, and siboot signs with it from then on. Both devices then share one
certificate, so on a free Apple Account neither has to revoke the other's, which
would stop the apps signed with it. siboot asks Apple first whether the
certificate is one of this Apple Account's; when it isn't, or was revoked,
nothing changes.

### Developer portal

Settings › **Developer portal** shows what Apple has for your team and changes
it, as SideStore's does, with the sign-in siboot keeps
([`siboot/devportal.py`](siboot/devportal.py)):

- **App IDs**, with the days each has left, the app that uses it and how many you
  can still register: register one, save its provisioning profile, set its app
  groups, or delete it.
- **Provisioning profiles**: save one as a file, delete one or all.
- **App groups**: add, rename, delete.
- **Devices**: register one (this iPhone is filled in when it isn't there yet),
  rename it, or remove it, which Apple may show as disabled.
- **Certificates** opens Tools › Certificates, and an App ID's **Add
  capabilities** Tools › Entitlements.

It reads the lists as it opens, and changes nothing until you tap. Deleting
asks first and says what goes with it: on a free Apple Account a deleted App ID
doesn't give back one of the 10, and its bundle ID stays taken until it
expires. Setting an App ID's app groups replaces those it had, so siboot reads
them from its profile first. When Apple refuses something, siboot shows
Apple's own words.

### Sources

The Sources tab lists the apps of AltStore-format sources: SideInstaller's own,
SideStore's, AltStore's and LiveContainer's, which it suggests, and any other
you add by its link. An app offers the newest version this iPhone's iOS runs,
going by the oldest and newest iOS its source gives, from each source and beta
track. The others are its version history, and those this iPhone can't run are
greyed out with the iOS they take. The list marks the apps you have and those
with an update, and an app's page has its screenshots and what's new in each
version. A source that can't be fetched says why, keeps the apps it had, and is
fetched again the next time Sources opens
([`siboot/sources.py`](siboot/sources.py)).

What the sources announce is at the top, under **News**. Tap a source to leave it
out for a while (**Read this source**), to hide its news, or to copy a
[link](#links) that adds it; the arrow beside it moves it up. **Export** gives the
links of all of them, one under the other, and **Import** takes such a list, from
siboot, SideInstaller or another store.

### Links

A link opens a-Shell, which runs what follows in it as a command. siboot's run
`siboot open` ([`siboot/links.py`](siboot/links.py)):

| Link | |
|---|---|
| `ashell://siboot%20open%20source%20<link>` | Adds the source at that `https://` link. **Copy a link that adds it**, in a source's popup, makes one. |
| `ashell://siboot%20open%20ipa%20<link>` | Downloads an IPA, to install from the Install tab. |
| `ashell://siboot%20open%20app%20<bundle ID>` | Opens the page of an app of your sources. |
| `ashell://siboot%20open%20sourceapp%20<link>%20<bundle ID>` | The same, for an app of the source at that link, which siboot offers to add. |
| `ashell://siboot%20open%20jit%20<bundle ID>` | Opens an app with JIT, as the Home Screen icons do (`lcjit` for one in LiveContainer). |

`<link>` is percent-encoded, and a-Shell mini's links start with `ashellmini://`.
siboot asks before it adds or downloads anything. Opening an app with JIT is the
one thing a link does without a question.

### Location

Tools › **Location** sets where this iPhone says it is, through Apple's developer
tools, as Xcode does ([`siboot/location.py`](siboot/location.py),
[`siboot/device/dvt.py`](siboot/device/dvt.py)): search for a place or move the map
under the pin, then tap **Set location**. **Save** keeps a place, and a tap on a
saved one sets it. It needs the developer disk image, as [JIT](#jit) does.

A route moves it. **Plan a route** goes along streets through the stops you add:
driving at each road's speed limit, with the road and its sign shown as it goes,
cycling or walking. **Play a GPX route** follows a GPX, KML or GeoJSON file, or a
list of coordinates, at the speed you pick or the one it was recorded at. At the
end the iPhone stays there, starts the route again or goes back to its real
location, as you choose.

iOS takes its own location back when nothing is sent for a while, so siboot sends
the place every 4 seconds, and where a route has got to every half second, on a
tunnel of its own. Quitting siboot or closing a-Shell gives the iPhone its own
location back.

The map is OpenStreetMap's, the search komoot's Photon and the routes FOSSGIS's
Valhalla ([`siboot/maps.py`](siboot/maps.py),
[`siboot/planner.py`](siboot/planner.py)): free servers with rules for fair use. So
siboot says who it is, searches only when you tap Search, leaves a second between
route requests, and keeps the map's pictures. Each server sees what any website
does, this iPhone's internet address, and what it's asked for: the part of the map,
the words, or the stops. Coordinates and saved places need none of them.

### Side by Side

Tools › **Side by Side** installs an app on someone else's iPhone, on the same
Wi-Fi network, as SideInstaller's does
([`siboot/sidebyside.py`](siboot/sidebyside.py)): SideInstaller, SideStore,
LiveContainer + SideStore, AltStore, or an IPA of yours.

1. **Pair.** Below iOS 27, type their iPhone's IP address (Settings › Wi-Fi › ⓘ):
   siboot goes straight to it, and it shows the Trust prompt a computer gets
   ([`siboot/pairing/trust.py`](siboot/pairing/trust.py)). On iOS 27 their iPhone
   pairs from its own Settings, as this one does. It may do so without the address,
   but on some networks it sees siboot only with it.
2. **Sign in, sign and install.** Use the owner's Apple ID: the app needs it again
   every 7 days. siboot uses it for this install and doesn't save it.
3. **Finish.** The app gets its pairing file, and siboot lists what's left to do
   on their iPhone.

Nothing of theirs stays here: the pairing and their sign-in are forgotten once the
app is on their iPhone, or with **Clear their details** after a run that stopped.
Your own Apple ID can sign it too, but then only you can refresh the app, and your
certificate isn't handed over with it.

### Colors

Settings › **Colors** has a main and a secondary color, each from eight
presets, a hex code or the color picker, as SideInstaller 2.7.0 has them. The
main one goes to buttons, icons, the glow at the top of each page, siboot's own
pictures and the Picture in Picture; the secondary one tints cards, popups and
quiet buttons, always as dark as siboot's own. The black behind them stays. A
main color too dark or too light to read is changed only where it has to be.

### Languages

siboot's page speaks English, Spanish, Italian, French, Portuguese (Brazil),
Dutch, Turkish, Russian, Arabic, Vietnamese, Simplified and Traditional Chinese,
Japanese and Korean, as SideInstaller does. It goes by the iPhone's language, or
the one picked in Settings › **Language**. In Arabic the page runs from right to
left; codes, the map and the log don't. The texts are in English in the code, and
the page looks each one up in its language's table as it draws it
([`siboot/language.py`](siboot/language.py),
[`siboot/assets/lang`](siboot/assets/lang)); one that isn't there stays English. So
do the log, the reports, the release notes, the terminal and what Shortcuts gets.

### Sounds

Taps, switches, a finished install and an error have SideInstaller's sounds, drawn
in code ([`siboot/sounds.py`](siboot/sounds.py)). Silent Mode mutes them, as
does iOS not saying whether it's on. Settings › **Sounds** says when that's why
nothing plays, and can have them play in Silent Mode too, or turn them off. In
Silent Mode they play as media, at its volume, and other apps' sound plays on.

### Report a problem

Settings › **Report a problem** opens an issue on GitHub that's filled in
([`siboot/report.py`](siboot/report.py)): what you wrote, the versions, the model,
how siboot connects, the step that failed, the log, and the crash logs you leave
ticked. Apple IDs, names, UDIDs and what a link carries are taken out of each line
before it's logged ([`siboot/redact.py`](siboot/redact.py)). A log too long for a
link is copied instead, for you to paste at the end of the issue. **Share the
report** gives you the same as a file, and **Preview** shows it first.

### How the page is kept to this iPhone, and to itself

([`siboot/web.py`](siboot/web.py))

- Every path starts with 128 random bits, kept from run to run so a page left
  open finds siboot again. Any app on the iPhone, and any website open in
  Safari, can reach a loopback port, but none can guess them.
- The listener is on 127.0.0.1 alone, and the Host header must name the
  loopback and the port: no DNS rebinding.
- What's tapped is POSTed as JSON, from the page's own origin when the browser
  names one, so a form on another site can't send it. Others open two kinds of
  address without the key. SideStore's, with its certificate, only starts a
  check, and nothing changes until you say yes. A file siboot hands to
  LiveContainer or Safari (an IPA, a Home Screen icon's profile) has 128 random
  bits of its own, and is gone once it's been taken.
- The page loads no script from anywhere else, can't be framed, and sends no
  referrer: its address carries the key. Pictures may come from the sources'
  own https addresses (their apps' icons and screenshots).
- Everything it shows from siboot is set as text, never as markup.
- An answer goes to the question that asked for it and no further: the password
  is never sent back to the page, and the log never holds an email, a password,
  a code or the page's key.

## How it runs in a-Shell

a-Shell runs WebAssembly (`wasm`, `wasm3`, `wasmkit`) with no sockets, so the
rootshell build's `siboot.wasm` can't run there; of a-Shell's runtimes only
Python and Node have BSD sockets. So this is siboot in Python, on BariStore's
engine for a-Shell, which BariStore ported from the same Rust core siboot's
rootshell build runs on ([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md),
MIT): HTTP (`http.py`), the pairing host and its announcement
(`siboot/pairing`), the tunnel, TCP stack and device services, JIT included
(`siboot/device`), Apple sign-in and the developer portal (`siboot/apple`),
and code signing (`siboot/sign`). siboot's own are the rootshell build's Rust
written again in Python: the app (`app.py`: its state, the install's steps,
the tools), what SideInstaller does for each app (`catalog.py` downloads,
`install.py` signs, `handoff.py` hands over), sources (`sources.py`), the page
(`web.py`, `web.html`, SideInstaller's art in `siboot/assets`), the developer
portal's pages (`devportal.py`), the update (`update.py`) and the commands
(`main.py`, `command.py`). What SideInstaller does in Swift or Rust and the
rootshell build never had is written from SideInstaller's: Customize
(`customize.py`, `tweaks.py`, `deb.py`, `zstd.py`, `sign/macho.py`), your own
certificate (`owncert.py`), the location (`location.py`, `routes.py`,
`planner.py`, `maps.py`, `device/dvt.py`), Side by Side (`sidebyside.py`,
`pairing/trust.py`), the reports (`report.py`, `redact.py`), the release notes
(`notes.py`), the sounds (`sounds.py`) and the commands for Shortcuts
(`commands.py`). It needs nothing but Python's standard library and
`cryptography`, both of which a-Shell ships (`cryptography` 3.4.8, built
without Rust: only what that version has is used).

What siboot relies on in a-Shell, as BariStore found it (in a-Shell's source,
and on its owner's iPhone):

- `sh` without `-c` is dash, so the piped install line runs; it has no `exit`
  or `cd` (they'd act on the window) and no `python3 -c`. `$HOME` can't be
  written; Documents can. A file in Documents/bin that starts with
  `#!/usr/bin/env python3` is a command.
- Python runs inside a-Shell's own process, so `ctypes` reaches UIKit and
  WebKit: siboot shows its page as BariStore shows its store, in a web view of
  its own, presented full screen over a-Shell's window
  ([`siboot/bridge.py`](siboot/bridge.py), [`siboot/objc.py`](siboot/objc.py)).
  It closes with siboot, and an update hands it to the next build. Where a step
  of that fails, a-Shell's browser shows the page, under a-Shell's own bar.
- Python runs a-Shell's commands through `subprocess`: `internalbrowser` (the
  window's own browser), `openurl`, `pbcopy`, `ifconfig`, and `progress`, which
  tells Shortcuts how a refresh goes.
- a-Shell runs in the background only while it plays media: silence, played
  through AVFoundation ([when](#when-you-leave-a-shell)), or a Picture in
  Picture of a canvas, requested on the paused video before it plays, inside
  the tap (the page's view would play it full screen otherwise).
- iOS takes a suspended app's sockets: siboot asks its own address every 3 s
  and makes the listener again when it stops answering. Pairing makes its
  sockets again after a suspension, and when they stop working. iOS can end the
  page's web process too: a page that stops asking siboot for its state is
  loaded again where it was.
- a-Shell mini is built from the same Swift: `TERM_PROGRAM=a-Shell`, the
  same commands and browser, and Python with `cryptography` (it lacks only
  Pillow, which siboot doesn't use). siboot names the app as the iPhone does
  (`APPNAME`, `ashell.app_name()`), in Files, Local Network and its texts.
- Pasted anywhere but a-Shell or a-Shell mini, the install line installs
  nothing and says where siboot runs; so does rootshell's old line.
- `shutil.rmtree` hung the whole program in a-Shell: siboot deletes files one
  by one.

### Pairing in a-Shell

iOS 27 lists a host under Settings › Privacy & Security › Developer Mode ›
"Pair with …" when it advertises `_remotepairing-pairable-host._tcp`, and then
dials it to pair. a-Shell has no multicast entitlement and declares no Bonjour
services, so the rootshell build's multicast announcement is refused. What gets
through, as BariStore found on an iPhone 14 with iOS 27.2.1: the same
announcement sent as unicast datagrams to port 5353 of this iPhone's own Wi-Fi
address, of the Wi-Fi subnet's broadcast address and of its IPv6 addresses.
mDNSResponder takes them while it has a question open, which Settings'
Developer Mode page has, so siboot sends them every second while it waits,
with a new host identity for each pairing, and withdraws them afterwards. The
code is made when Settings asks for it and shown on the page and in the
Picture in Picture (a-Shell can't post a notification); a mistyped code means
a new one at the next try, five tries in all. On a Wi-Fi that runs IPv6 alone,
siboot announces the IPv6 address it was given, and listens there too.

Closing the Picture in Picture lets iOS stop a-Shell, and Settings then has
nothing to show: "Pair with siboot" doesn't appear, or a tap on it goes
nowhere. Back in a-Shell, siboot announces itself again from new sockets (iOS
takes a stopped app's), and the pairing popup says how long a-Shell was
stopped, with the Picture in Picture's button. It also lists what to check when
the entry doesn't show: Developer Mode's page opened again, Wi-Fi, a-Shell's
Local Network access, and a restart.

### Below iOS 27: a pairing file from a computer

Below iOS 27, Settings has no "Pair with …", so siboot can't pair with the
iPhone it runs on. It connects with a pairing file made on a computer instead,
as SideInstaller's **Import pairing file** does
([`siboot/pairing/imported.py`](siboot/pairing/imported.py)): the **Import a
pairing file** card on the Install tab, or Tools › Pairing, picks it in Files.
A file holds one record or both:

- **Lockdown** (`HostCertificate`, `HostID`, `SystemBUID` and the rest):
  iLoader's file (**Manage Pairing File › Export**), idevice_pair's
  "Lockdown", jitterbugpair, pymobiledevice3, or the file StikDebug and
  SideStore use. It's the only kind that needs
  [no VPN](#with-no-vpn-a-pairing-file-with-a-lockdown-record).
- **RemotePairing** (`public_key`, `private_key`, `identifier`): idevice_pair's
  "Remote pairing", or iLoader's file, which holds both. It works through
  Loopback from iOS 17.4, and it's the only kind that works there from iOS
  26.4: lockdownd hangs up on Loopback at the first request.

Through Loopback, a file with both records tries lockdown first below iOS
26.4, and RemotePairing first from then on; if the first fails, siboot tries
the other. siboot gets this iPhone's iOS version from its Darwin kernel
(`os.uname()`).
Apps that take the pairing file get the imported one. SideStore gets each
record as a file of its own, with the protocol this iOS takes. SideInstaller
gets the file and its name. The iPhone refuses a file made for another iPhone,
or one made before it was erased or its trusted computers were reset; siboot
then says to make a new one. Pairing on iOS 27 replaces an imported file, and
**Forget** removes it.

### With no VPN: a pairing file with a lockdown record

SideInstaller 2.7.0's direct route. How siboot connects depends on the pairing:

| Pairing | siboot connects |
|---|---|
| The iPhone paired with itself (iOS 27), or a file with a RemotePairing record alone | through [Loopback](#loopback-wireguard), on Wi-Fi |
| A file with a lockdown record, on any iOS siboot runs on | by itself, over Wi-Fi or Personal Hotspot; Loopback is the backup, where it takes the file |

With a lockdown record siboot connects to lockdownd (port 62078) at this
iPhone's own address on Wi-Fi, or on Personal Hotspot (`bridge100`,
172.20.10.1: there as soon as the hotspot is on, with nobody joined). iOS
refuses an app a plain connection there. An IPv6 socket that carries IPv4,
bound to `lo0`, gets through, and lockdownd sees an address on one of the
iPhone's own networks, which is what it asks for since iOS 26.4. Then come a
lockdown session in TLS with the file's host certificate, lockdownd's heartbeat
(answered as long as a tunnel is open; tunnels share one, since iOS keeps a
single one for each pairing), and CoreDeviceProxy, which speaks the same
CDTunnel as the RemotePairing route
([`siboot/device/lockdown.py`](siboot/device/lockdown.py)). That these socket
calls work is [zhosix/ldprobe](https://github.com/zhosix/ldprobe)'s finding;
siboot writes them itself, with none of its code.

It opens at once or not at all, so siboot gives it 10 seconds. When it doesn't
open on one network, siboot tries the other if it's on, then Loopback if that's
on, else **Couldn't connect to this iPhone** asks for one of them and carries
on by itself once it's there. Where it failed before, Loopback goes first the
next time while it's on. On mobile data alone, **Join Wi-Fi** says to turn on
Wi-Fi or Personal Hotspot. a-Shell needs its Local Network access for this, as
for pairing: iOS counts the iPhone's own address on Wi-Fi as the local network,
and blocks it without a word.

SideInstaller measured it on an iPhone 16 with iOS 27.3.1 over Wi-Fi: the
tunnel up in 0.11 seconds and alive 37 seconds later. Over Personal Hotspot
and below iOS 27 nobody has tried it (ldprobe's issue 1 reports the hotspot
refused on iOS 27.2), and siboot's hasn't run in a-Shell on an iPhone yet.

### Signing in to Apple

A sign-in has to come from what Apple takes for a Mac or a PC. siboot gets that
identity from an anisette server, which never sees your Apple Account or its
password. **Auto** (Settings › Anisette server) starts with the server that
worked last, then goes through those listed there, iLoader's first, until one
works; one you pick yourself is the only one used. ani.sidestore.io, .app and
.zip come late: they've been on Apple's Mac library since December 2026, as
iLoader's is, and take the same identities, but they're one machine with
new.ani.sidestore.io, which is often busy.

Since 25 December 2026 Apple answers a sign-in that doesn't say which app it
comes from with error -20970, "Your account information was entered
incorrectly", without looking at the account. siboot says it's siboot.

Since about 20 December 2026 Apple refuses most new identities made without a
serial number before it looks at the account (error -29004, "possible
environment mismatch"), and never takes one it has refused. So siboot makes them
with one, `C02000010000`, as iLoader 2.4.9 does: on 28 December Apple took 55 of
55 made with one, and 6 of 116 made without. It's no real Mac's (the fourth
character of such a number is always a letter). An identity signs in with the
number it was made with. One from siboot 2.6.0 or older has none and goes on
without, so whoever is signed in stays signed in.

Up to 2.6.1 the number was `C02000000000`. Since about 1 January 2027 Apple
answers a sign-in that sends that one with -20970, whatever the address, as it
does one that names no app. It's the number that's refused, not the identity
made with it, so siboot makes another identity before it signs in with one of
those. One typed by hand in **Client config** is sent as it is: siboot then says
the error may come from there, and resetting it gets you the new number.

Every sideloader sends the same number, so Apple may stop taking it. After two
refusals siboot makes the next ones without, up to 20 on each of two servers,
which takes two and a half minutes at most. The one Apple takes is kept for the
next sign-ins. Apple asks for a verification code again after that, as for any
new Mac. The identity your saved sign-in belongs to stays until another has
signed in. If all are refused, siboot says that it isn't about your Apple
Account, and what to try.

SideStore signs in with the settings siboot gives it. Auto Rotation is off in
them, since older builds would go on to servers Apple refuses. Builds that pass
over those by themselves, as in LiveContainer's nightlies since 29 December 2026,
keep it on: with it off, one busy server ends their sign-in. siboot tells them by
their code. An install turns it on again there, even if you turned it off; Tools ›
Pairing, which can't see that code, leaves it as it is.

SideStore's own sign-in can stop at -29004 too. A new one that siboot installs
gets the serial number with its other settings: that of siboot's identity where
it's handed that, else the one above. One you've opened before is left alone,
since it may be signed in with an identity made without, unless it has the old
`C02000000000`: that's replaced when siboot installs SideStore again or gives it
a pairing file. If its sign-in still stops there, open SideStore's Settings ›
User Customizations, enter `C02000010000` as the serial number under Client
Configuration and tap Save Overrides, then use Reset adi.pb with "Keep header
customizations" on, and sign in.

Settings › Anisette server › **Client config** has what siboot tells Apple
about the device it signs in from, as SideStore's anisette client configuration
does: client info, user agent, device ID, local user ID, serial number, routing
info, locale, time zone and Xcode version, each beside the header it goes in.
An empty field is siboot's own value. **Use the server's** fills in the client
info and user agent your anisette server gives out; **Import** and **Export**
use SideStore's file, so either app reads the other's. To Apple, another client
info, device ID, local user ID or serial number is another device: siboot makes
an identity for it, keeps its own for later, and asks for your password at the
next sign-in. A SideStore that siboot installs gets the same config, since the
identity it's handed was made with it. Apple may refuse other values (one whose
client info has `<macOS;` gets HTTP 503). siboot then says that the config may
be why, and **Reset** brings its own values back
([`siboot/apple/anisette.py`](siboot/apple/anisette.py)).

When Apple can't be reached, siboot says which it is, and why the connection
failed: this iPhone has no internet, something blocks gsa.apple.com (a
firewall, a DNS filter, another VPN app), or no anisette server works. It asks
for no password then. A connection lost while signing says so too
([`siboot/apple/gsa.py`](siboot/apple/gsa.py)).

### Loopback: WireGuard

For an iPhone that paired with itself, and the backup for the rest: siboot
reaches the iPhone it runs on through a VPN that hands every connection
for 10.7.0.1 back to the iPhone, source and destination swapped: its pairing
service, its device tunnel and lockdownd take them as they take a computer's.
LocalDevVPN did that until it was taken down from the App Store (December
2026), and sing-box MT is going too, so it's WireGuard now. WireGuard can't hand
packets back by itself, so siboot answers it: while siboot runs, it's the
WireGuard server at 127.0.0.1:51820
([`siboot/device/wireguard.py`](siboot/device/wireguard.py)), and sends each
IPv4 packet for 10.7.0.1 back with the addresses swapped, as SideStore's
em_proxy does, with em_proxy's keys (SideStore's own WireGuard tunnel,
SideStore.conf, works too). **Save Loopback.conf** puts the tunnel in Files
(On My iPhone › a-Shell › siboot); in WireGuard, tap +, then Create from file
or archive, and pick it. [sideinstaller.net/loopback](https://sideinstaller.net/loopback)
has the same file. It works only while siboot runs, and WireGuard stops in
Airplane Mode. While another app holds the port (SideStore or SideInstaller,
in the background), siboot can't answer, and says to close that app.

siboot checks Loopback by connecting to 10.7.0.1 at a port it listens on
itself: the connection reaches it only through the loopback. When it's off,
Install and what you start show **Turn on Loopback**, and carry on by
themselves once it answers. If you changed LocalDevVPN's addresses, type the
new one in Settings › iPhone › **Device IP**.

### Mobile Data Mode (beta)

Only for a tunnel through Loopback: with a pairing file that
[needs no VPN](#with-no-vpn-a-pairing-file-with-a-lockdown-record), turn on
Personal Hotspot instead.

SideInstaller 2.3.0's Mobile Data Mode, the same way. On mobile data without
Wi-Fi, iOS refuses every new connection the loopback carries to the iPhone's
pairing service, on every port; in Airplane Mode it takes them, and a tunnel
opened then keeps working once mobile data is back (SideInstaller's notes:
iPhone 16, iOS 27.2.1). a-Shell's `ifconfig` tells Wi-Fi (an `en` interface
with an IPv4 address that isn't link-local: usually `en0`, but one iPhone14,5
had it on `en2`) from mobile data (a `pdp_ip` interface that is up with an
IPv4 address or a global IPv6 one).

So when what you start (an install, a refresh, a tool) needs a new tunnel on
mobile data alone, siboot asks whether to try Mobile Data Mode or use Wi-Fi,
the stable way. Tried, a popup walks you through Control Center to turn
Airplane Mode on (it carries on by itself once mobile data is gone and
Loopback still answers, and says so when it dropped), siboot opens
the tunnel, and another popup has Airplane Mode turned off before the sign-in,
the download, Apple's signing or JIT's disk image. Every device service goes
through that one tunnel on siboot's own TCP stack, and siboot keeps it while it
answers, as it does on Wi-Fi; JIT asks RSD for debugserver through it once the
disk image is on, instead of opening another. A task that ends in Airplane
Mode says it can go off. A refused dial on mobile data searches no other
port.

It needs a loopback that keeps running in Airplane Mode: LocalDevVPN, where
it's still installed. WireGuard stops there, so through WireGuard it isn't
offered: on mobile data alone, siboot says to join Wi-Fi.

What it doesn't cover: pairing (siboot shows itself to Settings at the Wi-Fi
address, so pairing needs Wi-Fi once), a tool's list read as its page opens
(skipped on mobile data alone until you tap), and `siboot refresh` with no
siboot running (no page to answer on). Every step is logged under "Mobile Data
Mode:". Like SideInstaller's, it hasn't been tried feature by feature on an
iPhone yet: whether a kept tunnel lasts through a sign-in with a code, and
whether `pdp_ip`'s IPv6 addresses linger in Airplane Mode, are unknowns.

### Where GitHub is blocked

Where GitHub is blocked (mainland China, Iran), it's reached only through
another VPN, and iOS runs one VPN at a time. With a pairing file that needs no
VPN there's nothing to switch: yours stays on. Any other needs Loopback from
the first step on. So while Loopback isn't on yet, Install gets the app
first, over whatever VPN is on, then asks to turn on Loopback. siboot keeps
each download: when GitHub can't be reached, it installs the copy it kept. A
custom IPA from Files needs no download at all, and the install line itself
falls back to jsDelivr. So does JIT's developer disk image, which comes from
doronz88/DeveloperDiskImage on raw.githubusercontent.com (SideInstaller #179:
GitHub answered HTTP 504).

Where Apple too is only reached through that VPN, turn on Settings › iPhone ›
**Pause to switch VPNs** (off by default). An install over Loopback then opens
the device link, waits while you turn on your own VPN and tap Continue, signs
in, downloads and signs, and asks for Loopback again when there's an app to
install. It isn't needed with a pairing file that needs no VPN, and it covers
installs, not refreshes.

### Proxy

Settings › **Proxy** takes an HTTP or SOCKS5 proxy, for a network that blocks Apple
or GitHub ([`siboot/http.py`](siboot/http.py)). Signing in, the sources, updates and
downloads go through it. What goes to the iPhone, a Watch or an Apple TV doesn't,
nor do the pictures the page loads by itself. siboot tries the proxy before it
keeps it. The connection to Apple stays encrypted, so a proxy sees which servers
siboot talks to, not your password.

## Building

```sh
python3 ashell/build.py
```

writes `bin/siboot.zip` (the same bytes from the same files) and puts its
SHA-256 and version into `install.sh`. The version is `VERSION` in
`siboot/__init__.py`.

Pushing main publishes it: `install.sh` and `bin/siboot.zip` are read from it
(`BRANCH`), by the install line and by `siboot update`. raw.githubusercontent.com
caches each file for about 5 minutes and jsDelivr for 12 hours, so after a
push, purge them on jsDelivr
(`https://purge.jsdelivr.net/gh/FrizzleM/siboot@main/ashell/install.sh` and
`…/ashell/bin/siboot.zip`). A copy that doesn't match install.sh's SHA-256 is
passed over for the next host.

A beta for the people sent its link comes from a site of its own, so nothing
is pushed for it:

```sh
python3 ashell/build.py --beta https://beta.example.com 2.6.0-beta.1 out
```

`out` is what the site serves: `install.sh`, which its install line names, and
what `siboot update` reads. That siboot installs the SideInstaller beta there
instead of the release: `SideInstaller.ipa`, by its `version`, `build` and
`sha256` in `sideinstaller.json`. Each beta takes the next number.

## Tests

```sh
cd ashell
for t in tests/test_*.py; do python3 -I "$t"; done
```

They want Python 3.13 or later (the stand-in iPhone's TLS-PSK uses `ssl`'s PSK
callbacks; the rest also runs on 3.12), `cryptography` (a-Shell's 3.4.8 is
what they're run with), and OpenSSL 3 and `dash` on the PATH. With Node there
too, the page's language lookup is run on every text in every language, else that
skips. With these three set, the Python is checked against Rust, else those tests
skip:

```sh
# SRP, SipHash and OPACK against the rootshell build's own code
mkdir -p tests/peers/oracle/main-src
for f in srp.rs siphash.rs pairing/opack.rs; do cp ../rootshell/src/$f tests/peers/oracle/main-src/; done
(cd tests/peers/oracle && cargo build --release)    # ORACLE=tests/peers/oracle/target/release/oracle
(cd tests/peers/smolpeer && cargo build --release)  # SMOLPEER=…/smolpeer: the TCP stack against smoltcp
(cd tests/peers/wgpeer && cargo build --release)    # WGPEER=…/wgpeer: the WireGuard server against boringtun
(cd ../rootshell && cargo build)                    # SIBOOT_RUST=../rootshell/target/debug/siboot: signatures
```

`SIBOOT_HOME` moves Documents/.siboot, and `SIBOOT_DEVICE=host:port` points
siboot at a stand-in iPhone (it passes the Wi-Fi and Loopback check, and
siboot starts no WireGuard server). `SIBOOT_DIRECT=address:port` is where a
lockdownd is dialled with no VPN instead of this machine's own addresses
(empty: nowhere, which the tests set, so none knocks on a Mac's own port
62078), and `SIBOOT_IOS=26.4` the iOS siboot takes itself to run on.
siboot runs from its source too, its page at the address it prints:

```sh
cd ashell && python3 -c "import sys; sys.path.insert(0, '.'); from siboot import launcher; sys.exit(launcher.run([]))"
```

## What's been tested

- **2.7.0** (work in progress), what BariStore 1.7.5 had and siboot didn't:
  [App IDs](#app-ids) taken over, the [Apple Watch](#apple-watch), the
  [Apple TV](#apple-tv), [LiveContainer](#livecontainer)'s installs and copies,
  Home Screen icons and [your own JIT scripts](#jit), [links](#links), Update all,
  [Sources](#sources)' news, import, export and order, and the [proxy](#proxy).
  Whole installs and refreshes ran against stand-ins: Apple's portal, the iPhone, a
  Watch, an Apple TV that pairs by a code, HTTP and SOCKS5 proxies. A Watch app
  signed here passes `codesign --verify --strict` on a Mac, and the page's new
  screens were looked at in a browser. **None of it has run on an iPhone, an Apple
  Watch or an Apple TV, or with a real Apple Account.**
  Looking for the app when iOS's answer to an install is lost, and the message for
  a banned profile (0xe8008024), ran against stand-ins too.
  [#30](https://github.com/FrizzleM/siboot/pull/30) did the first its own way on
  2.6.0, and answered iOS's keepalive probes: on an iPhone 11 Pro with iOS 18.7.8
  three of three installs of a 200 MB app then worked.
- **2.6.2** (January 2027): [sign-in](#signing-in-to-apple) gets past error
  -20970 with another serial number, as iLoader 2.4.9 does. Run from a Mac with
  an empty address, through ani.iloader.app: the old number got -20970, and the
  new one was read, also where 2.6.1's identity was saved. Two people then signed
  in on their iPhones ([#38](https://github.com/FrizzleM/siboot/issues/38),
  [#39](https://github.com/FrizzleM/siboot/issues/39)). SideStore's own sign-in
  after an install is still to be tried.
- **2.6.1** (December 2026): [sign-in](#signing-in-to-apple) gets past error
  -29004 with a serial number, as SideInstaller 2.7.3 does. Run from a Mac with
  made-up addresses, through five anisette servers: 25 of 25 sign-ins got to
  Apple's answer about the address, 24 with their first identity, in 4 to 8
  seconds. A real account, an iPhone, and SideStore's sign-in after an install
  are still to be tried.
- **2.6.0** (December 2026), what SideInstaller had and siboot didn't.
  - siboot's page [full screen](#the-app), as BariStore shows its store, in
    [ten languages](#languages) and with [sounds](#sounds).
  - [Customize](#customize),
    [your own certificate](#signing-with-your-own-certificate),
    [several Apple IDs](#several-apple-ids), [Location](#location),
    [Side by Side](#side-by-side), [Report a problem](#report-a-problem), what's
    installed and has an update in [Sources](#sources), an app's provisioning
    profile, the card of an app with [JIT](#jit), downloads that go on from where
    they stopped, the release notes and the note about a newer siboot, and
    installs that [go on behind other apps](#when-you-leave-a-shell).
  - [`siboot refresh` from a Shortcut](#refreshing-from-shortcuts): Execute
    Command ended it with "The operation took too long to complete". Execute
    Long Command does the refresh and shows how it goes, and siboot answers
    Execute Command in time, saying what to use instead. And
    [SideInstaller's other Shortcuts actions](#other-commands-in-a-shortcut), as
    commands.
  - Settings › [Developer portal](#developer-portal), and the anisette server's
    [Client config](#signing-in-to-apple), as SideStore has them.
  - Fixed since 2.5.0: a start held up by a slow name lookup (20 seconds in the
    simulator), a finished message that took the last install's remaining steps
    with it when it was closed, links in an IPA that lead out of the app, and a
    certificate's long name under its button.

  The view was tested in the iOS 27.3 simulator (iPhone 18 Pro Max, iPad mini),
  where a small app in a-Shell's place runs siboot in its own process: shown,
  quit and opened again, handed over in an update, turned, the keyboard, the
  swipe back, the file and color pickers, the share sheet, the Home Screen and
  back, and its web process killed. The page's 53 screens and popups were drawn in
  each language in WebKit, at an iPhone's width, and looked through for cut or
  English texts; the translations haven't been read by native speakers. Stand-ins
  took the place of Apple's services (the portal, the client config, several Apple
  IDs), of the iPhone (its location service, and another iPhone's lockdownd for
  Side by Side) and of a-Shell (Shortcuts' two actions). Edited apps' load commands
  were run by a Mac's own dyld, the packages' zstd reader checked against the real
  zstd, the sounds against SideInstaller's, sample for sample, and the map, its
  search and the routes with a few requests to their servers. On a Mac with Python
  3.15 and `cryptography` 3.4.8: 646 tests pass, none skipped (on 3.12, all but the
  few that need 3.13). Not yet run on an iPhone: a tweaked app, a location, an
  install on someone else's iPhone (nor has SideInstaller's Side by Side been) and
  whether iOS keeps a-Shell running through an install are the first things to try
  there.
- **2.5.0** (December 2026), what SideInstaller 2.7.0 has for siboot.
  - A pairing file with a lockdown record connects
    [with no VPN](#with-no-vpn-a-pairing-file-with-a-lockdown-record), with
    Loopback as the backup.
  - [Sign-in](#signing-in-to-apple) gets past errors -20970 and -29004, and says
    why Apple couldn't be reached. Against Apple itself, from a Mac on 25
    December: a real account signed in, and seven sign-ins with made-up ones all
    got to the account check, after 1 to 26 identities.
  - Pairing takes five tries for the code, works on a Wi-Fi with IPv6 alone,
    says what to do when no port answers, and writes the pairing file into
    every copy of an app.
  - [Installs](#the-app): [Pause to switch VPNs](#where-github-is-blocked), an
    app made for a newer iOS stopped before it's signed, a Cancel that ends a
    download at once, and only the steps left at the end.
  - Tools: [a certificate from another device](#one-certificate-on-two-devices),
    [the versions this iOS runs](#sources), a search in [JIT](#jit), and
    [colors](#colors).
  - Fixed since 2.4.0: iOS 27.3 read as 28.3, a tunnel's heartbeat that went on
    after the tunnel closed, and a disk image cut short that was kept as whole.

  Tested against stand-ins: a lockdownd reached through the same kind of socket
  (at 127.0.0.1 in place of a Wi-Fi address), with networks that come and go; a
  GrandSlam that refuses identities; a developer portal, app sources and
  downloads that stall. SRP against two exchanges of Apple's CoreUtils, .p12
  files made by OpenSSL the current and the older way, the page's shades against
  SideInstaller's Swift code on 42,000 colors, and the page's new states in a
  browser. On a Mac with Python 3.15 and `cryptography` 3.4.8: 338 tests pass,
  none skipped (on 3.12, all but the three that need 3.13). Not yet run on an
  iPhone. The connection with no VPN was measured in SideInstaller, on an iPhone
  16 with iOS 27.3.1 over Wi-Fi; whether a-Shell gets the same is the first
  thing to try.
- **2.4.0** (December 2026), SideInstaller's Import pairing file: iOS 17 to
  26, which can't pair with themselves, connect with a pairing file made on a
  computer, RemotePairing or lockdown
  ([how](#below-ios-27-a-pairing-file-from-a-computer)), and JIT mounts Xcode's
  personalized disk image below iOS 26.4. Also on main since 2.3.0: JIT as
  StikDebug serves it, with a script per app, and JIT in LiveContainer
  ([JIT](#jit), from siboot X); the pairing service looked for as BariStore
  1.3.3 does, Wi-Fi on any `en`, and SideInstaller handed the certificate it
  was signed with (siboot X); ani2.iloader.app, and Xcode's certificates left
  out of revoking (iLoader 2.4.4, isideload). Tested against a stand-in
  lockdownd (TLS with the file's host certificate, the heartbeat, two tunnels
  under one, a file it doesn't know, the hang-up of iOS 26.4) and a stand-in
  image mounter, and the import clicked through in a browser as iOS 18.5. On a
  Mac with Python 3.15 and `cryptography` 3.4.8: 215 tests pass, 11 skipped.
  Not yet run on an iPhone.
- **2.3.0** (December 2026), LocalDevVPN taken down from the App Store and
  sing-box MT going too: [Loopback](#loopback-wireguard) through WireGuard with siboot as
  its server; the check is a TCP connection back to siboot, and **Turn on
  Loopback** shows how wherever Loopback is off. The WireGuard server against boringtun
  (Cloudflare's WireGuard, what em_proxy runs on) playing the WireGuard app
  with SideStore.conf's keys: packets back swapped, 3,000 of 1,420 bytes
  whole, IPv6 dropped, the tunnel back at once after siboot or the app
  started again, or after the socket was taken; the port another app holds;
  Mobile Data Mode not offered through WireGuard. On a Mac with Python 3.15
  and `cryptography` 3.4.8: 164 tests pass, 5 skipped. Not yet run on an
  iPhone with WireGuard.
- **2.2.0** (December 2026), SideInstaller's Mobile Data Mode (beta): on
  mobile data without Wi-Fi, what you start offers it, has Airplane Mode turned
  on for the tunnel and off for the internet, and keeps the tunnel
  ([how](#mobile-data-mode-beta)); a refused dial on mobile data no longer
  searches the other ports; pairing says it needs Wi-Fi. Tested with a stand-in
  network (ifconfig's text for Wi-Fi, mobile data and Airplane Mode) and
  iPhone: whole installs and tasks through the popups, declining, the kept
  tunnel, the page's own loads, `siboot refresh` without the page, and the
  page clicked through in a browser. On a Mac with Python 3.15 and
  `cryptography` 3.4.8: 145 tests pass, 5 skipped. Not yet run on an iPhone.
- **2.1.1** (December 2026), SideInstaller 2.4.2's fixes for what siboot
  shares: SideStore's certificate from SideStore builds on AltSign, which
  write it with the empty password ("Wrong password" before; SideInstaller
  #130), and JIT's developer disk image from jsDelivr when GitHub doesn't
  answer (#179); My apps links the Shortcut for `siboot refresh`. Tested
  against SideInstaller's p12 fixtures (AltSign's, OpenSSL 1.x's 3DES and RC2,
  SideStore 0.6.4's unencrypted one), OpenSSL's and LibreSSL's reading of
  them, RFC 2268's RC2 vectors, and a stand-in GitHub answering 504. On a Mac
  with Python 3.15 and `cryptography` 3.4.8: 132 tests pass, 5 skipped (the
  Rust oracles and smolpeer, not built here). Not yet run on an iPhone.
- **2.1.0** (December 2026), from what people reported on Discord:
  `siboot refresh` (and `refresh` typed in siboot's window) for a Shortcut, as
  BariStore's `baristore refresh` does it; pairing that makes its sockets again
  after iOS stopped a-Shell (the Picture in Picture closed), says so in its
  popup, and lists what to check when "Pair with siboot" doesn't show; an
  IPA's Apple Watch app and what macOS added to it (`__MACOSX/`, `._` files:
  Nightflix's newest IPA) left out of signing. On a Mac with Python 3.15 and
  `cryptography` 3.4.8 and 51: 121 tests pass, 5 skipped (the Rust oracles
  and smolpeer, not built here). `Page.test_actions` failed in the whole run
  on 2.0.1, its first install ending before the second asked; that install
  now waits. Not yet run on an iPhone.
- **2.0.1** (December 2026), BariStore 1.3.0 and 1.3.1's fixes for what siboot
  shares: a code Apple sends by text message or call signs in (2.0.0's HTTP
  client failed every such request with "'Headers' object is not iterable";
  BariStore's test of Apple's endpoints over the real client now runs here
  too, and failed on 2.0.0), a-Shell mini named as the iPhone names it, and
  the install lines outside a-Shell. 113 tests pass on a Mac. Not yet run in
  a-Shell mini.
- **2.0.0** (December 2026), on a Mac, with Python 3.15 and 3.12 and
  `cryptography` 3.4.8: 108 tests, none skipped. BariStore's engine tests:
  sign-in against a scripted GrandSlam, the tunnel and TLS-PSK against a
  stand-in iPhone and OpenSSL, JIT serving, the TCP stack against smoltcp,
  code signing against OpenSSL and page for page against the rootshell
  build's Rust signer, SRP, SipHash and OPACK against the rootshell build's
  Rust, and a whole pairing: the announcement to a stand-in mDNSResponder, a
  mock iPhone tapping it and typing the code. siboot's: the rootshell build's
  Rust tests, ported; each app signed with a stand-in developer portal
  (SideStore's group and `ALTCertificate.p12`, AltStore's sealed pairing,
  LiveContainer's SideStore inside, Madeira's Increased Memory Limit, a free
  team out of App IDs); every hand-over written into a stand-in container;
  downloads checked and kept; sources; the page's server (its key, Host and
  Origin checks, uploads, actions); installs through all eight steps
  (SideStore, the IPA got before Loopback where GitHub is blocked and a
  download there that broke off, a custom IPA and its App ID question, Cancel
  while a popup waits); My apps' refresh,
  SideStore's certificate, the pairing written into apps; and the install line
  piped into dash against a local server (a bad copy passed over, siboot
  started at its end and quit from its page), the command it leaves,
  `siboot update`, and siboot run from that command, found again
  from a second one, and quit. The page in a browser at iPhone size, on
  siboot's Python server: every tab, the install up to the pairing popup and
  its Cancel; Tools › Pairing with a stand-in for the pairing (no
  announcement): the code on the page and on the Picture in Picture's canvas,
  its Show Picture in Picture button, Cancel; SideStore's certificate off
  a-Shell; Settings, its log and Quit.
- **On an iPhone** (the test line, 1 December 2026): the install line, after
  its heredoc was taken out (a-Shell's `cat` read the terminal and the line
  hung), and siboot running after it.
- **Not yet run in a-Shell on an iPhone**: the install line opening siboot,
  `internalbrowser`,
  `openurl`, the Picture in Picture during pairing, signing and installing,
  the hand-overs, refreshes, JIT, and SideStore's certificate through Safari.
  BariStore runs the same engine in a-Shell (the install line, its page in
  a-Shell's browser, pairing with the Picture in Picture, sign-in, signing and
  installing, a refresh from a Shortcut, seen working on its owner's iPhone);
  the zip siboot imports from is new to it.
