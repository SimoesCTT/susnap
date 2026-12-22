PREFIX ?= /usr
DESTDIR ?=
install:
	install -Dm755 susnap.py $(DESTDIR)$(PREFIX)/bin/susnap
	install -Dm644 packaging/susnap.desktop $(DESTDIR)$(PREFIX)/share/applications/susnap.desktop
	install -Dm644 packaging/susnap.png $(DESTDIR)$(PREFIX)/share/icons/hicolor/256x256/apps/susnap.png
	install -Dm644 LICENSE $(DESTDIR)$(PREFIX)/share/licenses/susnap/LICENSE
test:
	python3 -m unittest discover -s tests -v
