# SuSnap — Snap Store GUI for openSUSE

Ubuntu has a Snap Store app. openSUSE doesn't. So we made one.

SuSnap searches the Snap Store, lists your installed snaps, and installs,
removes and refreshes snaps — talking to snapd's REST API over
`/run/snapd.socket`, with a `snap` CLI fallback. Install/remove raises the
normal desktop administrator password prompt (`pkexec`); SuSnap never sees
your password. Pure Python 3 standard library + Tkinter, no other
dependencies.

Featured on the front page: [ferrilint](https://snapcraft.io/ferrilint),
[unic](https://snapcraft.io/unic),
[tesseract-ctt](https://snapcraft.io/tesseract-ctt) and
[vega-calc](https://snapcraft.io/vega-calc).

## Install on openSUSE

First make sure snapd itself is installed and running:

```sh
sudo zypper addrepo --refresh https://download.opensuse.org/repositories/system:/snappy/openSUSE_Leap_16.0 snappy
sudo zypper --gpg-auto-import-keys refresh snappy
sudo zypper install snapd python3-tk
sudo systemctl enable --now snapd snapd.apparmor
```

Then install SuSnap (per-user, no root):

```sh
tar xzf susnap-0.2.1.tar.gz
cd susnap-0.2.1
./install.sh
susnap
```

SuSnap then appears in your application menu as **SuSnap**.
System-wide: `sudo make install` (or build the RPM from
`packaging/susnap.spec`).

## Use

- Type a name, press Enter — results come straight from the Snap Store.
- **Installed** lists what is on the machine.
- Results show each snap's icon; selecting one shows a larger icon and
  screenshot thumbnails (fetched from the Snap Store, cached in
  `~/.cache/susnap/icons`).
- Select a snap for details; **Install / Remove / Reinstall / Refresh** act on it,
  with live progress from snapd.
- `susnap --check` diagnoses snapd/socket/CLI availability;
  `susnap search <term>` works headless.

## Honest limits

- A snap-packaged SuSnap cannot manage other snaps without Canonical
  granting the super-privileged `snapd-control` interface, so the supported
  route is the tarball/RPM above, not `snap install susnap` (the
  `snap/snapcraft.yaml` is ready if that grant is ever given).
- First snap install on a fresh system also pulls the `core24`/`snapd`
  base snaps; that is snapd, not SuSnap, being slow.

## Tests

```sh
make test   # 21 unit tests, fake snapd socket, no snapd needed
```

## Licence

Source-Available Licence 1.0 — see [LICENSE](LICENSE). Individual use is
open; Linux distributions may not package or redistribute it without prior
written permission.

Built by A. Simões (SimoesCTT). Paid tools and bundles:
https://payhip.com/SimoesCTT
