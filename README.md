siboot is SideInstaller from a terminal: it installs SideInstaller, SideStore, LiveContainer + SideStore, Madeira,
AltStore or any IPA onto the iPhone it runs on, with your own Apple Account, and has SideInstaller's tools. No computer,
no certificate. iOS 27+ is required.

**rootshell** ([`rootshell/`](rootshell#readme)): siboot runs in [rootshell](https://apps.apple.com/app/id6755794662),
with [LocalDevVPN](https://apps.apple.com/app/id6755608044). Set rootshell up as its [README](rootshell#running-it)
says, then paste this into rootshell (the test line, on the `rootshell` branch):

```sh
sh -c "$(curl -fsSL https://raw.githubusercontent.com/FrizzleM/siboot/rootshell/rootshell/install.sh)"
```

**Open Minis** ([`minis/`](minis#readme)): the first siboot, discontinued since Apple removed Open Minis from the App
Store. It still works where Open Minis is installed, and installs SideInstaller only. Its instructions are at
https://sideinstaller.net/install.html
