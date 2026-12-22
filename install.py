#!/usr/bin/env python3
"""Install or remove the user-local Linux Palette launcher."""

import argparse
from pathlib import Path
import shutil
import sys


def desktop_quote(value: Path) -> str:
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"') + '"'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--uninstall", action="store_true")
    args = parser.parse_args()
    app_dir = Path.home() / ".local/share/linux-palette"
    launcher = Path.home() / ".local/share/applications/linux-palette.desktop"
    if args.uninstall:
        if launcher.exists() and ("StartupWMClass=io.github.LeBao1309.LinuxPalette" in launcher.read_text()
                                  or "StartupWMClass=local.caelestia.Palette" in launcher.read_text()):
            launcher.unlink()
        (app_dir / "palette.py").unlink(missing_ok=True)
        app_dir.rmdir() if app_dir.is_dir() and not any(app_dir.iterdir()) else None
        return
    app_dir.mkdir(parents=True, exist_ok=True)
    launcher.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path(__file__).with_name("palette.py"), app_dir / "palette.py")
    launcher.write_text("[Desktop Entry]\nType=Application\nName=Linux Palette\n"
        "Comment=Create and export image colour palettes\n"
        f"Exec={desktop_quote(Path(sys.executable))} {desktop_quote(app_dir / 'palette.py')}\n"
        "Icon=preferences-desktop-theme\nTerminal=false\nCategories=Graphics;\n"
        "StartupWMClass=io.github.LeBao1309.LinuxPalette\n")


if __name__ == "__main__":
    main()
