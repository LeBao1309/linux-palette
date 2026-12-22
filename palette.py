#!/usr/bin/env python3
"""Preview wallpaper palettes and apply one through Caelestia's theme API."""

import json
import os
import re
from pathlib import Path
import shutil
import sys
from datetime import datetime

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Gdk, Gio, GLib

from materialyoucolor.hct import Hct
from materialyoucolor.dynamiccolor.material_dynamic_colors import MaterialDynamicColors
from materialyoucolor.scheme import SchemeTonalSpot, SchemeVibrant, SchemeExpressive, SchemeFidelity, SchemeFruitSalad, SchemeMonochrome, SchemeNeutral, SchemeRainbow, SchemeContent
from PIL import Image

VARIANTS = ("tonalspot", "vibrant", "expressive", "fidelity", "fruitsalad", "monochrome", "neutral", "rainbow", "content")
HARMONIES = ("Material", "Analogous", "Complementary", "Split complement", "Triadic", "Custom")
SWATCHES = ("primary", "primaryContainer", "onPrimary", "secondary", "secondaryContainer", "onSecondary", "tertiary", "tertiaryContainer", "onTertiary", "surface", "surfaceContainer", "onSurface", "error")


def hct_hex(hue: float, chroma: float, tone: float) -> str:
    return f"{Hct.from_hct(hue % 360, chroma, tone).to_int() & 0xffffff:06x}"


def harmonize(palette: dict[str, str], harmony: str, mode: str) -> dict[str, str]:
    result = dict(palette)
    if harmony in ("Material", "Custom"):
        return result
    base = Hct.from_int(int(result["primary"], 16) | 0xff000000)
    offsets = {
        "Analogous": (0, 30, 60),
        "Complementary": (0, 180, 150),
        "Split complement": (0, 150, 210),
        "Triadic": (0, 120, 240),
    }[harmony]
    for role, offset in zip(("primary", "secondary", "tertiary"), offsets):
        hue = base.hue + offset
        chroma = max(base.chroma, 32) if role == "primary" else max(base.chroma * .8, 28)
        tone = 80 if mode == "dark" else 40
        result[role] = hct_hex(hue, chroma, tone)
        result[role + "Container"] = hct_hex(hue, chroma * .65, 30 if mode == "dark" else 90)
        result["on" + role.title()] = hct_hex(hue, chroma * .25, 20 if mode == "dark" else 100)
    return result


def image_seeds(image: Path) -> list[tuple[str, Hct | None]]:
    with Image.open(image) as source:
        sample = source.convert("RGB")
        sample.thumbnail((128, 128))
        quantized = sample.quantize(colors=12)
        counts = quantized.getcolors() or []
        rgb = quantized.getpalette()
    candidates = []
    for count, index in counts:
        start = index * 3
        colour = Hct.from_int(0xff000000 | (rgb[start] << 16) | (rgb[start + 1] << 8) | rgb[start + 2])
        if colour.chroma >= 12 and 12 <= colour.tone <= 92:
            candidates.append((count, colour))
    if not candidates:
        return [("Dominant", None)]
    selected = set()
    seeds = [("Dominant", None)]
    for name, key, reverse in (
        ("Vivid detail", lambda item: item[1].chroma * item[0] ** .25, True),
        ("Bright detail", lambda item: item[1].tone + item[1].chroma * .2, True),
        ("Deep detail", lambda item: item[1].tone - item[1].chroma * .1, False),
    ):
        for _, colour in sorted(candidates, key=key, reverse=reverse):
            if colour.to_int() not in selected:
                seeds.append((name, colour))
                selected.add(colour.to_int())
                break
    return seeds


def palette_for(image: Path, variant: str, mode: str, seed: Hct | None = None) -> dict[str, str]:
    if not image.is_file():
        raise FileNotFoundError(image)
    if seed is None:
        with Image.open(image) as source:
            sample = source.convert("RGB")
            sample.thumbnail((128, 128))
            quantized = sample.quantize(colors=12)
            index = max(quantized.getcolors() or [(0, 0)])[1]
            rgb = quantized.getpalette()
            colour = rgb[index * 3:index * 3 + 3]
        seed = Hct.from_int(0xff000000 | colour[0] << 16 | colour[1] << 8 | colour[2])
    schemes = dict(zip(VARIANTS, (SchemeTonalSpot, SchemeVibrant, SchemeExpressive,
        SchemeFidelity, SchemeFruitSalad, SchemeMonochrome, SchemeNeutral,
        SchemeRainbow, SchemeContent)))
    scheme = schemes[variant](seed, mode == "dark", 0.0)
    return {role.name: f"{role.get_hct(scheme).to_int() & 0xffffff:06x}"
            for role in MaterialDynamicColors().all_colors}


def initial_image() -> Path | None:
    link = Path.home() / ".local/state/caelestia/wallpaper/current"
    if link.is_file():
        return link.resolve()
    for folder in (Path.home() / "Pictures/Wallpapers", Path.home() / "Pictures"):
        if folder.is_dir():
            for path in sorted(folder.iterdir()):
                if path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                    return path
    return None


def export_palette(path: Path, image: Path, mode: str, variant: str, colours: dict[str, str]):
    payload = {"image": str(image), "mode": mode, "variant": variant, "colours": colours}
    path.write_text(json.dumps(payload, indent=2) + "\n")


class PaletteApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=os.environ.get("CAELESTIA_PALETTE_APP_ID", "local.caelestia.Palette"))
        self.image = initial_image()
        try:
            self.seeds = image_seeds(self.image) if self.image else [("Dominant", None)]
        except (OSError, ValueError):
            self.image = None
            self.seeds = [("Dominant", None)]
        self.palette = None

    def do_activate(self):
        self.window = Gtk.ApplicationWindow(application=self, title="Linux Palette")
        self.window.set_default_size(1000, 690)
        css = Gtk.CssProvider()
        css.load_from_data(b"""
            window { background: #111719; color: #e5efed; }
            .hero { font-size: 24px; font-weight: 700; color: #e7f4f1; }
            .hint { color: #a5b9b4; }
            .palette-card { background: #1b2527; border: 1px solid #354447;
                            border-radius: 14px; padding: 10px; }
            .sidebar { background: #192224; border-radius: 16px; padding: 18px; }
            .step { font-size: 14px; font-weight: 700; color: #a6d9d1; }
            .apply-button { background: #a6d9d1; color: #102322; font-weight: 700; }
            button { border-radius: 10px; padding: 8px 14px; }
            entry { border-radius: 8px; }
        """)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_margin_top(18)
        outer.set_margin_bottom(18)
        outer.set_margin_start(18)
        outer.set_margin_end(18)
        self.window.set_child(outer)
        heading = Gtk.Label(label="Wallpaper → palette", xalign=0)
        heading.add_css_class("hero")
        outer.append(heading)
        hint = Gtk.Label(label="Pick an image, choose a style, then preview and export your palette.", xalign=0)
        hint.add_css_class("hint")
        outer.append(hint)

        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18, vexpand=True)
        outer.append(content)
        sidebar_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.sidebar_panel = sidebar_panel
        sidebar_panel.add_css_class("sidebar")
        sidebar_panel.set_size_request(300, -1)
        sidebar_panel.set_hexpand(False)
        content.append(sidebar_panel)
        sidebar_scroll = Gtk.ScrolledWindow(vexpand=True)
        sidebar_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sidebar_scroll.set_min_content_width(300)
        sidebar_scroll.set_max_content_width(300)
        sidebar_scroll.set_propagate_natural_width(False)
        self.sidebar_scroll = sidebar_scroll
        sidebar_panel.append(sidebar_scroll)
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        sidebar.add_css_class("sidebar")
        sidebar_scroll.set_child(sidebar)
        sidebar.append(Gtk.Label(label="1 · IMAGE", xalign=0, css_classes=["step"]))
        choose = Gtk.Button(label="Choose wallpaper image…")
        choose.connect("clicked", self.choose_image)
        sidebar.append(choose)
        self.path_label = Gtk.Label(label=self.image.name if self.image else "Choose an image", xalign=0)
        self.path_label.set_ellipsize(3)
        self.path_label.set_max_width_chars(34)
        self.path_label.set_tooltip_text(str(self.image) if self.image else "")
        sidebar.append(self.path_label)

        sidebar.append(Gtk.Separator())
        sidebar.append(Gtk.Label(label="2 · CHOOSE A LOOK", xalign=0, css_classes=["step"]))
        sidebar.append(Gtk.Label(label="Colour from photo", xalign=0))
        self.seed_picker = Gtk.DropDown.new_from_strings([name for name, _ in self.seeds])
        self.seed_picker.connect("notify::selected", self.refresh)
        sidebar.append(self.seed_picker)
        self.variant = Gtk.DropDown.new_from_strings(VARIANTS)
        self.variant.connect("notify::selected", self.refresh)
        self.mode = Gtk.DropDown.new_from_strings(("dark", "light"))
        self.mode.set_selected(0)
        self.mode.connect("notify::selected", self.refresh)
        self.harmony_index = 0
        self.harmony_buttons = []
        looks = Gtk.FlowBox(column_spacing=6, row_spacing=6, selection_mode=Gtk.SelectionMode.NONE)
        looks.set_min_children_per_line(2)
        looks.set_max_children_per_line(2)
        for index, label in enumerate(("Balanced", "Soft", "Bold", "Contrast", "Playful", "Custom")):
            button = Gtk.ToggleButton(label=label)
            button.set_size_request(105, 42)
            button.connect("clicked", self.choose_harmony, index)
            looks.insert(button, -1)
            self.harmony_buttons.append(button)
        self.harmony_buttons[0].set_active(True)
        sidebar.append(looks)
        self.recipe_hint = Gtk.Label(xalign=0, wrap=True, css_classes=["hint"])
        sidebar.append(self.recipe_hint)
        sidebar.append(Gtk.Label(label="Material style", xalign=0))
        sidebar.append(self.variant)
        sidebar.append(Gtk.Label(label="Dark or light", xalign=0))
        sidebar.append(self.mode)
        sidebar.append(Gtk.Separator())
        sidebar.append(Gtk.Label(label="3 · MAKE IT YOURS", xalign=0, css_classes=["step"]))
        self.edit_mode = Gtk.ToggleButton(label="Fine tune colours…")
        self.edit_mode.connect("toggled", self.toggle_edit)
        sidebar.append(self.edit_mode)
        self.show_all = Gtk.CheckButton(label="Show all 120 colour roles")
        self.show_all.connect("toggled", self.render_swatches)
        self.show_all.set_visible(False)
        sidebar.append(self.show_all)
        apply = Gtk.Button(label="Apply to Caelestia")
        apply.add_css_class("apply-button")
        apply.connect("clicked", self.apply)
        sidebar_panel.append(apply)
        export = Gtk.Button(label="Export palette JSON…")
        export.connect("clicked", self.export)
        sidebar_panel.append(export)
        self.status = Gtk.Label(xalign=0, wrap=True)
        self.status.set_max_width_chars(30)
        sidebar_panel.append(self.status)

        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, hexpand=True)
        self.main = main
        content.append(main)
        self.main_heading = Gtk.Label(label="Preview", xalign=0, css_classes=["step"])
        main.append(self.main_heading)
        self.preview = Gtk.Picture()
        self.preview.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.preview.set_can_shrink(True)
        self.preview.set_size_request(-1, 210)
        image_frame = Gtk.ScrolledWindow()
        image_frame.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.NEVER)
        image_frame.set_min_content_height(210)
        image_frame.set_max_content_height(210)
        image_frame.set_child(self.preview)
        main.append(image_frame)
        self.image_frame = image_frame
        self.palette_heading = Gtk.Label(label="Palette colours", xalign=0, css_classes=["step"])
        main.append(self.palette_heading)
        scroll = Gtk.ScrolledWindow(vexpand=True)
        main.append(scroll)
        self.swatches = Gtk.FlowBox(column_spacing=12, row_spacing=12, selection_mode=Gtk.SelectionMode.NONE)
        self.swatches.set_valign(Gtk.Align.START)
        self.swatches.set_vexpand(False)
        scroll.set_child(self.swatches)
        self.edits = {}
        self.refresh()
        self.window.present()
        GLib.timeout_add(200, self.reset_sidebar_scroll)

    def reset_sidebar_scroll(self):
        self.sidebar_scroll.get_vadjustment().set_value(0)
        return False

    def choose_image(self, *_):
        dialog = Gtk.FileDialog(title="Choose wallpaper")
        dialog.open(self.window, None, self.image_chosen)

    def image_chosen(self, dialog, result):
        try:
            image = Path(dialog.open_finish(result).get_path())
            seeds = image_seeds(image)
            self.image, self.seeds = image, seeds
            self.seed_picker.set_model(Gtk.StringList.new([name for name, _ in self.seeds]))
            self.seed_picker.set_selected(0)
            self.path_label.set_text(image.name)
            self.path_label.set_tooltip_text(str(image))
            self.refresh()
        except GLib.Error:
            pass
        except (OSError, ValueError) as exc:
            self.status.set_text(f"Cannot read image: {exc}")

    def refresh(self, *_):
        try:
            variant = VARIANTS[self.variant.get_selected()]
            mode = ("dark", "light")[self.mode.get_selected()]
            base = palette_for(self.image, variant, mode, self.seeds[self.seed_picker.get_selected()][1])
            self.palette = harmonize(base, HARMONIES[self.harmony_index], mode)
            self.preview.set_file(Gio.File.new_for_path(str(self.image)))
            self.recipe_hint.set_text({
                "Material": "Balanced colours drawn from the image.",
                "Analogous": "Neighbouring hues for a calm, cohesive look.",
                "Complementary": "Opposing hues for strong visual contrast.",
                "Split complement": "Contrast with softer accent colours.",
                "Triadic": "Three lively colour families.",
                "Custom": "Start from the image, then edit every colour.",
            }[HARMONIES[self.harmony_index]])
            self.render_swatches()
            self.status.set_text("Preview only. Your desktop changes when you press Apply.")
        except Exception as exc:
            self.palette = None
            self.status.set_text(f"Preview failed: {exc}")

    def render_swatches(self, *_):
        if self.palette is None:
            return
        while child := self.swatches.get_first_child():
            self.swatches.remove(child)
        self.edits = {}
        names = (sorted(self.palette) if self.show_all.get_active() else SWATCHES) if self.edit_mode.get_active() else ("primary", "secondary", "tertiary", "surface", "onSurface")
        for name in names:
            colour = self.palette[name]
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            box.add_css_class("palette-card")
            box.set_valign(Gtk.Align.START)
            paint = Gtk.DrawingArea()
            paint.set_size_request(125, 72)
            rgba = Gdk.RGBA()
            rgba.parse("#" + colour)
            paint.set_draw_func(lambda _a, cr, w, h, c=rgba: (cr.set_source_rgba(c.red, c.green, c.blue, c.alpha), cr.rectangle(0, 0, w, h), cr.fill()))
            box.append(paint)
            box.append(Gtk.Label(label=name))
            entry = Gtk.Entry(text="#" + colour)
            entry.set_width_chars(9)
            entry.connect("changed", self.edit_colour, name, paint)
            entry.set_visible(self.edit_mode.get_active())
            box.append(entry)
            self.edits[name] = entry
            self.swatches.insert(box, -1)

    def toggle_edit(self, *_):
        editing = self.edit_mode.get_active()
        self.show_all.set_visible(editing)
        self.image_frame.set_visible(not editing)
        self.main_heading.set_text("Fine tune each colour" if editing else "Preview")
        self.palette_heading.set_text("Click a HEX value to edit it" if editing else "Palette colours")
        self.edit_mode.set_label("← Back to preview" if editing else "Fine tune colours…")
        self.render_swatches()

    def choose_harmony(self, _button, index):
        self.harmony_index = index
        for position, button in enumerate(self.harmony_buttons):
            button.set_active(position == index)
        self.refresh()

    def edit_colour(self, entry, name, paint):
        value = entry.get_text().lstrip("#")
        if not re.fullmatch(r"[0-9a-fA-F]{6}", value):
            entry.add_css_class("error")
            return
        entry.remove_css_class("error")
        self.palette[name] = value.lower()
        rgba = Gdk.RGBA()
        rgba.parse("#" + value)
        paint.set_draw_func(lambda _a, cr, w, h, c=rgba: (cr.set_source_rgba(c.red, c.green, c.blue, c.alpha), cr.rectangle(0, 0, w, h), cr.fill()))
        paint.queue_draw()

    def apply(self, *_):
        if self.palette is None:
            self.status.set_text("Generate a valid preview first.")
            return
        if any(entry.has_css_class("error") for entry in self.edits.values()):
            self.status.set_text("Fix invalid HEX values before applying.")
            return
        try:
            from caelestia.utils.paths import scheme_path
            from caelestia.utils.scheme import Scheme, get_scheme
            from caelestia.utils.theme import apply_colours
            from caelestia.utils.material.generator import gen_scheme
        except ImportError:
            self.status.set_text("Caelestia CLI is needed for Apply. Use Export instead.")
            return
        backup = scheme_path.with_name("scheme-before-palette-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".json")
        try:
            shutil.copy2(scheme_path, backup)
            current = get_scheme()
            mode = ("dark", "light")[self.mode.get_selected()]
            variant = VARIANTS[self.variant.get_selected()]
            target = Scheme({"name": "dynamic", "flavour": current.flavour,
                             "mode": mode, "variant": variant, "colours": current.colours})
            base = gen_scheme(target, Hct.from_int(0xff000000 | int(self.palette["primary"], 16)))
            base.update(self.palette)
            scheme = Scheme({"name": "dynamic", "flavour": current.flavour,
                             "mode": mode, "variant": variant, "colours": base})
            scheme.save()
            apply_colours(scheme.colours, scheme.mode)
            if json.loads(scheme_path.read_text())["colours"]["primary"] != self.palette["primary"]:
                raise RuntimeError("scheme file did not retain the selected palette")
            self.status.set_text("Scheme saved. Check the live desktop theme.")
            self.status.set_tooltip_text(str(backup))
        except Exception as exc:
            if backup.exists():
                shutil.copy2(backup, scheme_path)
            self.status.set_text(f"Apply failed; scheme restored. Other theme files may need recovery: {exc}")

    def export(self, *_):
        if self.palette is None or any(entry.has_css_class("error") for entry in self.edits.values()):
            self.status.set_text("Generate a palette and fix HEX values first.")
            return
        dialog = Gtk.FileDialog(title="Export palette", initial_name="palette.json")
        dialog.save(self.window, None, self.export_chosen)

    def export_chosen(self, dialog, result):
        try:
            path = Path(dialog.save_finish(result).get_path())
            export_palette(path, self.image, ("dark", "light")[self.mode.get_selected()],
                VARIANTS[self.variant.get_selected()], self.palette)
            self.status.set_text("Palette exported.")
            self.status.set_tooltip_text(str(path))
        except GLib.Error:
            pass
        except OSError as exc:
            self.status.set_text(f"Export failed: {exc}")


if __name__ == "__main__":
    if "--check" in sys.argv:
        image = initial_image()
        if image is None:
            raise SystemExit("No image found; choose one in the GUI")
        for variant in ("tonalspot", "vibrant", "expressive"):
            palette = palette_for(image, variant, "dark")
            print(variant, palette["primary"], palette["surface"])
    else:
        raise SystemExit(PaletteApp().run(sys.argv))
