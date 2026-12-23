# Linux Palette

Create, preview, edit and export a Material colour palette from an image. The GUI runs on Linux with GTK 4. Caelestia is an optional integration for applying the palette to a desktop theme.

## Requirements

- Python 3.11 or newer
- GTK 4 and PyGObject (`python-gobject` on Arch Linux)
- Pillow (`python-pillow` on Arch Linux)
- `materialyoucolor` (`python-materialyoucolor` on Arch Linux)
- Optional: `caelestia-cli` for **Apply to Caelestia**

Install GTK 4, PyGObject, Pillow and Python's venv module from your distribution, then install `materialyoucolor` in a venv that can see system packages:

```sh
python3 -m venv --system-site-packages .venv
.venv/bin/pip install 'materialyoucolor>=3,<4'
.venv/bin/python palette.py
.venv/bin/python install.py
```

Example distribution packages: Ubuntu 24.04: `python3-gi gir1.2-gtk-4.0 python3-pil python3-venv`; Fedora: `python3-gobject gobject-introspection gtk4 python3-pillow`; Arch: `python-gobject gtk4 python-pillow`. Use your distribution's package manager to install them. The application has no background service.

## Run

```sh
python3 palette.py
```

Choose an image and one of nine independent colour styles. Each style sets its own relationships among accents, tonal levels and surface colour. Open **Color Studio**, select a colour role, then preview a candidate in either tab:

- **Pick:** click or drag in the Chroma/Tone field, adjust Hue, enter a HEX value, or click a saved/image swatch.
- **Mix:** choose colours A, B and C with the colour pickers or click swatches into the selected slot. Click or drag in the triangle: corners keep a source colour, edges blend two, and the centre blends all three. Arrow keys move the selected point; Tone lightens or darkens the result. Mixing uses digital OKLab interpolation, not physical paint simulation.

The original and candidate colours appear together. **Use colour for selected role** is the only action that changes that role; **Discard preview** and **Undo last role change** are available. Save candidate colours as reusable swatches. Other roles stay as they are. **Export palette JSON** saves the current palette, recipe and saved swatches independently of Caelestia. **Apply to Caelestia** requires an existing Caelestia installation and saves the prior scheme in Caelestia's state directory before changing it. The image used as a colour source is not set as the wallpaper.

Use **Open saved palette JSON** to continue editing a previously exported palette. Invalid JSON or colour values are rejected before replacing the current palette. Old mixing-board spots are retained in JSON and their source colours become saved swatches. If the original image has moved, the saved colours still load; choose a new image before generating another recipe.

The GUI looks for the current Caelestia wallpaper when available, then an image in `~/Pictures/Wallpapers` or `~/Pictures`. You can choose any image from the GUI on any Linux desktop.

## Install launcher

### Flatpak (distribution-independent)

The Flatpak package uses the GNOME runtime for GTK 4 and bundles the Python libraries, so it can run on distributions that provide Flatpak without matching system Python packages. From the repository root, build and install it with:

```sh
flatpak-builder --user --install --force-clean build-dir packaging/flatpak/io.github.LeBao1309.LinuxPalette.yml
flatpak run io.github.LeBao1309.LinuxPalette
```

The sandbox can read files under the home directory. Live desktop theme integration is disabled in Flatpak; palette preview and export remain available.

### Arch Linux / CachyOS (AUR)

New AUR account registration is currently closed, so the package is not yet listed in AUR. Install the reviewed local `PKGBUILD` with `yay` (which also resolves its AUR dependencies):

```sh
git clone https://github.com/LeBao1309/linux-palette.git
yay -Bi linux-palette/packaging/aur
linux-palette
```

The package installs a desktop launcher and the `linux-palette` command. It uses system Python packages and does not run a service. To update, run `git -C linux-palette pull` and `yay -Bi linux-palette/packaging/aur` after a new version is released. To remove it, run `yay -Rns linux-palette`. The package will be submitted to AUR when account registration is available.

### User-local install from source

```sh
python3 install.py
```

This installs the application under `~/.local/share/linux-palette` and a desktop launcher under `~/.local/share/applications`. Run the installer with the same Python interpreter that has the dependencies; it records that interpreter in the launcher. Run `python3 install.py --uninstall` to remove those installed files. The source checkout stays intact.

The Linux checks workflow exercises tests, GUI startup, Color Studio Mix, installation and uninstallation on Ubuntu 24.04 and Fedora under Xvfb. Local verification used CachyOS; the workflow results must pass on GitHub before claiming those distributions are verified.

The launcher starts `io.github.LeBao1309.LinuxPalette`. The application runs without a background service. Triangle Mix sources, position and Tone are saved in palette JSON; earlier JSON files remain readable.

## Scope

JSON export works on any desktop. Live preview supports Caelestia and KDE Plasma when their session APIs are available. Plasma components only change when the active Plasma Style follows the system color scheme. GNOME and standalone Wayland bars are not yet supported because their palette APIs are limited or specific to each bar application.

## License

MIT. See [LICENSE](LICENSE).
