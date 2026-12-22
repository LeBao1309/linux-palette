# Linux Palette

Create, preview, edit and export a Material colour palette from an image. The GUI runs on Linux with GTK 4. Caelestia is an optional integration for applying the palette to a desktop theme.

## Requirements

- Python 3.11 or newer
- GTK 4 and PyGObject (`python-gobject` on Arch Linux)
- Pillow (`python-pillow` on Arch Linux)
- `materialyoucolor` (`python-materialyoucolor` on Arch Linux)
- Optional: `caelestia-cli` for **Apply to Caelestia**

On Arch Linux, install the core dependencies with `sudo pacman -S gtk4 python-gobject python-pillow`. Install `python-materialyoucolor` from a package source available to your distribution. The application has no background service.

## Run

```sh
python palette.py
```

Choose an image, select one of nine recipes grouped as Modern, Medieval and Eccentric, then use **Fine tune colours** to edit a role. Select its name and choose from photo and recipe suggestions, add arbitrary colours to **My palette**, adjust Hue/Chroma/Tone for that role, open the system colour picker, or enter a HEX value. Each role changes independently. **Export palette JSON** saves the current palette, recipe and My palette colours independently of Caelestia. **Apply to Caelestia** requires an existing Caelestia installation and saves the prior scheme in Caelestia's state directory before changing it. The image used as a colour source is not set as the wallpaper.

Use **Open saved palette JSON** to continue editing a previously exported palette. Invalid JSON or colour values are rejected before replacing the current palette. If the original image has moved, the saved colours still load; choose a new image before generating another recipe.

The GUI looks for the current Caelestia wallpaper first, then an image in `~/Pictures/Wallpapers` or `~/Pictures`. You can choose any other image from the GUI.

## Install launcher

```sh
python install.py
```

This installs the application under `~/.local/share/linux-palette` and a desktop launcher under `~/.local/share/applications`. Run `python install.py --uninstall` to remove those installed files. The source checkout stays intact.

## Scope

JSON export works without Caelestia. Direct theme application currently supports Caelestia only. GNOME, KDE and other desktops have different theme APIs and are not modified by this application.

## License

MIT. See [LICENSE](LICENSE).
