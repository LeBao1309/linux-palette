#!/usr/bin/env python3
"""Exercise the installed GTK GUI without changing a desktop theme."""

from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image
from palette import HARMONIES, PaletteApp, image_seeds, triangle_mix
from gi.repository import Gdk, GLib


def main():
    temporary = TemporaryDirectory()
    image = Path(temporary.name) / "sample.png"
    Image.new("RGB", (32, 32), "#138ca7").save(image)
    app = PaletteApp()
    app.image = image
    app.seeds = image_seeds(image)
    app.register(None)
    app.activate()
    context = GLib.MainContext.default()
    while context.pending():
        context.iteration(False)
    assert app.window.get_visible()
    signatures = set()
    for index in range(len(HARMONIES)):
        app.harmony_picker.set_selected(index)
        signatures.add(tuple(app.palette[role] for role in
                             ("primary", "secondary", "tertiary", "surface")))
    assert len(signatures) == len(HARMONIES)
    app.edit_mode.set_active(True)
    app.studio_stack.set_visible_child_name("mix")
    colours = ("ff0000", "00ff00", "0000ff")
    for picker, colour in zip(app.mix_pickers, colours):
        rgba = Gdk.RGBA()
        assert rgba.parse("#" + colour)
        picker.set_rgba(rgba)
    original = dict(app.palette)
    app.mix_point = (1 / 3, 1 / 3, 1 / 3)
    app.mix_ratio_changed()
    assert app.candidate_colour == triangle_mix(colours, app.mix_point)
    assert app.palette == original
    app.use_candidate()
    assert app.palette[app.active_role] == app.candidate_colour
    app.window.close()
    temporary.cleanup()
    print("GUI smoke PASS")


if __name__ == "__main__":
    main()
