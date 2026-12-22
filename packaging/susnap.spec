Name:           susnap
Version:        0.2.1
Release:        1%{?dist}
Summary:        Snap Store GUI for openSUSE - search, install, remove snaps
License:        SUSE-NonFree
URL:            https://github.com/SimoesCTT/susnap
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch
BuildRequires:  make
Requires:       python3 >= 3.9
Requires:       python3-tk
Requires:       snapd
Requires:       polkit
Requires:       hicolor-icon-theme

%description
Ubuntu ships a Snap Store GUI; openSUSE does not. SuSnap fills the gap:
search the Snap Store, list installed snaps, and install, remove,
reinstall or refresh them through snapd's REST API, with the polkit
administrator prompt for privileged actions (pkexec fallback), with app
icons and screenshot thumbnails from the Snap Store.
Standard-library Python/Tkinter, no other dependencies.
Licence: Source-Available Licence 1.0 (see LICENSE); individual use is
open, Linux distributions may not package or redistribute SuSnap without
prior written permission. This package is published by the author.

%prep
%autosetup

%build
%set_build_flags
# nothing to compile (noarch Python)

%install
make install DESTDIR=%{buildroot} PREFIX=%{_prefix}
# pin interpreter for rpmlint (env-script-interpreter)
sed -i '1s|.*|#!/usr/bin/python3|' %{buildroot}%{_bindir}/susnap

%files
%license LICENSE
%{_bindir}/susnap
%{_datadir}/applications/susnap.desktop
%dir %{_datadir}/icons
%dir %{_datadir}/icons/hicolor
%dir %{_datadir}/icons/hicolor/256x256
%dir %{_datadir}/icons/hicolor/256x256/apps
%{_datadir}/icons/hicolor/256x256/apps/susnap.png

%changelog
* Tue Dec 22 2026 A. Simoes <amexsimoes@gmail.com> - 0.2.1-1
- Fix remove/reinstall: send X-Allow-Interaction so snapd can raise the
  polkit prompt (0.2.0 was refused login-required with no prompt)
- Reinstall button (remove + install), classic-confinement install with
  confirmation, cancelled prompts are not retried via pkexec
- pkexec fallback uses absolute snap/pkexec paths, clear 126/127 errors

* Tue Dec 22 2026 A. Simoes <amexsimoes@gmail.com> - 0.2.0-1
- App thumbnails: icons in the results list and detail pane, screenshot
  thumbnails, fetched from the Snap Store API and disk-cached

* Tue Dec 22 2026 A. Simoes <amexsimoes@gmail.com> - 0.1.0-1
- First release: search, installed list, install/remove/refresh via snapd API
