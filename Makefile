PREFIX ?= /usr
DESTDIR ?=
install:
	install -Dm755 ferrisnap.py $(DESTDIR)$(PREFIX)/bin/ferrisnap
	install -Dm644 packaging/ferrisnap.desktop $(DESTDIR)$(PREFIX)/share/applications/ferrisnap.desktop
	install -Dm644 packaging/ferrisnap.png $(DESTDIR)$(PREFIX)/share/icons/hicolor/256x256/apps/ferrisnap.png
	install -Dm644 LICENSE $(DESTDIR)$(PREFIX)/share/licenses/ferrisnap/LICENSE
test:
	python3 -m unittest discover -s tests -v
