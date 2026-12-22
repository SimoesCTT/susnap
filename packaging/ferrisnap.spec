Name:           ferrisnap
Version:        0.1.0
Release:        1%{?dist}
Summary:        Snap Store GUI for openSUSE - search, install, remove snaps
License:        LicenseRef-Source-Available-1.0
URL:            https://github.com/SimoesCTT/ferrisnap
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch
Requires:       python3 >= 3.9
Requires:       python3-tk
Requires:       snapd
Recommends:     polkit

%description
Ubuntu ships a Snap Store GUI; openSUSE does not. FerriSnap fills the gap:
search the Snap Store, list installed snaps, and install, remove or refresh
them through snapd's REST API, with a pkexec password prompt for privileged
actions. Standard-library Python/Tkinter, no other dependencies.

%prep
%autosetup

%build
# nothing to compile

%install
make install DESTDIR=%{buildroot} PREFIX=%{_prefix}

%files
%license LICENSE
%{_bindir}/ferrisnap
%{_datadir}/applications/ferrisnap.desktop
%{_datadir}/icons/hicolor/256x256/apps/ferrisnap.png

%changelog
* Tue Dec 22 2026 A. Simoes <amexsimoes@gmail.com> - 0.1.0-1
- First release: search, installed list, install/remove/refresh via snapd API
