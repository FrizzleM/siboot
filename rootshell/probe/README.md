# siboot probe

rootshell 1.0.17 compiled its WebAssembly runtime out of the App Store build,
and 1.0.18 dropped its multicast entitlement, so siboot for rootshell no longer
runs. A siboot without WebAssembly would run its engine in Safari and use
rootshell only to relay connections, with rootshell's own `nc`. This probe
checks, on an iPhone, what that would need. It changes nothing on the iPhone.

| Test | What it checks |
|---|---|
| 1 | rootshell's `nc` reaches lockdownd at 10.7.0.1:62078 through LocalDevVPN (a `QueryType` request). |
| 2 | Settings › Privacy & Security › Developer Mode lists "Pair with siboot probe" when `nc -u` sends siboot's announcement unicast to the iPhone's own Wi-Fi address (no multicast). Also checks whether Settings connects to rootshell's port when it's tapped. |
| 3.0 | What Safari gives a page served by rootshell: secure context, cross-origin isolation, WebAssembly, `Atomics.wait` in a worker. |
| 3.1–3.3 | A command from the page to rootshell and back. Then lockdownd through rootshell, from Safari, fed by `tail -f` or by `nc -l -k`. |
| 3.4–3.5 | Uploads from Safari into rootshell (4 KB, 64 KB, 1 MB) and back, compared byte for byte. |
| 3.6 | A response that stays open (`tail -f file \| nc -l`). |
| 4.1–4.2 | Whether a Safari page keeps running while Settings is in front, without sound and with silence playing. Pairing needs it to. |

## Running it

On Wi-Fi, with LocalDevVPN connected, first set rootshell › Settings ›
General › Location Diary Mode on, Mode **Session Only**. "Auto During Active
Sessions" keeps rootshell running for SSH and a few commands, which
WebAssembly programs were, but not for a script. Then in a rootshell tab:

```sh
sh -c "$(curl -fsSL https://raw.githubusercontent.com/FrizzleM/siboot/probe/rootshell/probe/probe.sh)"
```

Follow the terminal for tests 1 and 2, then the page Safari opens. The results
end up on the page (Copy results) and in `~/.siboot-probe/results.txt`. Close
the rootshell tab afterwards: that stops what the probe left running.

## Files

- `probe.sh`: runs in rootshell. It serves the page and answers its commands.
- `probe.html`: the page.
- `make-files.py`: makes the binary files below, which rootshell's `printf` can't write:
  - `query.bin`: the lockdown request.
  - `bytes.bin`: the bytes 0–255.
  - `announce-head.bin`, `goodbye-head.bin`: siboot's announcement, without its address.

## What the simulator showed

Run in rootshell 1.0.18 (185), built from source for the iOS simulator, against
a stand-in lockdownd and the Mac's own mDNSResponder:

- **`$(…)` and pipelines.** rootshell's `sh` runs no pipeline inside `$(…)`:
  the whole script stops there.
- **Spaces in `${…}`.** `${x#* }` must be quoted, since the word ends at the
  space.
- **Reserved words.** `done)` can't be a `case` pattern.
- **Starting at once.** Commands started together with `&` can trip each other
  up under ios_system. Each `&` in the probe is followed by a short `sleep`.
- **`tail -f | nc -l`.** It can stall while other `tail -f` run, so the page
  gets every answer from a short, finite `nc`.
- **The announcement works.** mDNSResponder takes the unicast announcement
  that `nc -u` sends, but only in the first ~3 s of a new browse. A second
  browse of a type that is already being browsed doesn't open that window
  again.
