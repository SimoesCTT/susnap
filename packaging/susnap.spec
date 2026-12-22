Name:           susnap
Version:        0.2.0
Release:        1%{?dist}
Summary:        Snap Store GUI for openSUSE - search, install, remove snaps
License:        LicenseRef-Source-Available-1.0
URL:            https://github.com/SimoesCTT/susnap
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch
BuildRequires:  make
Requires:       python3 >= 3.9
Requires:       python3-tk
Requires:       snapd
Recommends:     polkit

%description
Ubuntu ships a Snap Store GUI; openSUSE does not. SuSnap fills the gap:
search the Snap Store, list installed snaps, and install, remove or refresh
them through snapd's REST API, with a pkexec password prompt for privileged
actions, with app icons and screenshot thumbnails from the Snap Store.
Standard-library Python/Tkinter, no other dependencies.

%prep
%autosetup

%build
%set_build_flags
# nothing to compile (noarch Python)

%install
make install DESTDIR=%{buildroot} PREFIX=%{_prefix}

%files
%license LICENSE
%{_bindir}/susnap
%{_datadir}/applications/susnap.desktop
%{_datadir}/icons/hicolor/256x256/apps/susnap.png

%changelog
* Tue Dec 22 2026 A. Simoes <amexsimoes@gmail.com> - 0.2.0-1
- App thumbnails: icons in the results list and detail pane, screenshot
  thumbnails, fetched from the Snap Store API and disk-cached

* Tue Dec 22 2026 A. Simoes <amexsimoes@gmail.com> - 0.1.0-1
- First release: search, installed list, install/remove/refresh via snapd API
