#!/usr/bin/env python3
"""Preview wallpaper palettes and apply one through Caelestia's theme API."""

import json
import importlib.util
import math
from functools import lru_cache
import os
import re
from pathlib import Path
import shutil
import sys
from datetime import datetime

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Gdk, Gio, GLib, GObject

from materialyoucolor.hct import Hct
from materialyoucolor.dynamiccolor.material_dynamic_colors import MaterialDynamicColors
from materialyoucolor.scheme import SchemeTonalSpot, SchemeVibrant, SchemeExpressive, SchemeFidelity, SchemeFruitSalad, SchemeMonochrome, SchemeNeutral, SchemeRainbow, SchemeContent
from PIL import Image

VARIANTS = ("tonalspot", "vibrant", "expressive", "fidelity", "fruitsalad", "monochrome", "neutral", "rainbow", "content")
HARMONIES = ("Editorial Mono", "Digital Accent", "Gallery Contrast",
             "Illuminated Manuscript", "Cathedral Glass", "Heraldic Banner",
             "Acid Orchid", "Glitch Duotone", "Candy Brutalism")
RECIPE_GROUPS = ("Modern",) * 3 + ("Medieval",) * 3 + ("Eccentric",) * 3
RECIPE_HINTS = (
    "Quiet, image-tinted neutrals for long reading sessions.",
    "One vivid colour from the image, with restrained support.",
    "A near-neutral gallery canvas with a measured opposing accent.",
    "Image-coloured ink, warm parchment and a small gold accent.",
    "Two jewel hues found in the image, framed by quiet stone.",
    "A heraldic emblem, counter-colour and restrained gold.",
    "An unexpected orchid-like shift from the image's vivid hue.",
    "A deliberate digital clash of two opposing colours.",
    "Playful colour clusters from the image, kept off text surfaces.",
)
SWATCHES = ("primary", "primaryContainer", "onPrimary", "secondary", "secondaryContainer", "onSecondary", "tertiary", "tertiaryContainer", "onTertiary", "surface", "surfaceContainer", "onSurface", "error")
MIX_BACKGROUND = "f4f1eb"
MIX_RADIUS = 72


def contrast_ratio(first: str, second: str) -> float:
    def luminance(value):
        channels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        linear = [channel / 12.92 if channel <= .04045 else ((channel + .055) / 1.055) ** 2.4 for channel in channels]
        return sum(channel * weight for channel, weight in zip(linear, (.2126, .7152, .0722)))
    a, b = luminance(first), luminance(second)
    return (max(a, b) + .05) / (min(a, b) + .05)


def hct_hex(hue: float, chroma: float, tone: float) -> str:
    return f"{Hct.from_hct(hue % 360, chroma, tone).to_int() & 0xffffff:06x}"


def _linear(channel: float) -> float:
    return channel / 12.92 if channel <= .04045 else ((channel + .055) / 1.055) ** 2.4


@lru_cache(maxsize=128)
def _oklab(value: str) -> tuple[float, float, float]:
    r, g, b = (_linear(int(value[i:i + 2], 16) / 255) for i in (0, 2, 4))
    l = (0.4122214708*r + 0.5363325363*g + 0.0514459929*b) ** (1/3)
    m = (0.2119034982*r + 0.6806995451*g + 0.1073969566*b) ** (1/3)
    s = (0.0883024619*r + 0.2817188376*g + 0.6299787005*b) ** (1/3)
    return (0.2104542553*l + 0.7936177850*m - 0.0040720468*s,
            1.9779984951*l - 2.4285922050*m + 0.4505937099*s,
            0.0259040371*l + 0.7827717662*m - 0.8086757660*s)


def _from_oklab(l: float, a: float, b: float) -> str:
    x = (l + 0.3963377774*a + 0.2158037573*b) ** 3
    y = (l - 0.1055613458*a - 0.0638541728*b) ** 3
    z = (l - 0.0894841775*a - 1.2914855480*b) ** 3
    channels = (4.0767416621*x - 3.3077115913*y + 0.2309699292*z,
                -1.2684380046*x + 2.6097574011*y - 0.3413193965*z,
                -0.0041960863*x - 0.7034186147*y + 1.7076147010*z)
    def encoded(channel):
        channel = max(0, min(1, channel))
        return 12.92*channel if channel <= .0031308 else 1.055*channel ** (1/2.4) - .055
    return "".join(f"{round(encoded(channel)*255):02x}" for channel in channels)


def mixed_colour(strokes: list[tuple[str, float, float]], x: float, y: float) -> str | None:
    weighted = []
    for colour, px, py in strokes:
        distance = ((x-px)**2 + (y-py)**2) ** .5
        if distance < MIX_RADIUS:
            weighted.append(((1-distance/MIX_RADIUS)**2, _oklab(colour)))
    if not weighted:
        return None
    total = sum(weight for weight, _ in weighted)
    background = max(0, 1-total)
    if background:
        weighted.append((background, _oklab(MIX_BACKGROUND)))
        total += background
    return _from_oklab(*(sum(weight*lab[i] for weight, lab in weighted)/total for i in range(3)))


def suggested_colours(palette: dict[str, str], seeds: list[tuple[str, Hct | None]],
                      mode: str) -> list[tuple[str, str]]:
    families = [("Primary", Hct.from_int(0xff000000 | int(palette["primary"], 16))),
                ("Secondary", Hct.from_int(0xff000000 | int(palette["secondary"], 16))),
                ("Tertiary", Hct.from_int(0xff000000 | int(palette["tertiary"], 16)))]
    families.extend((name, colour) for name, colour in seeds if colour is not None)
    tones = (30, 50, 70, 90) if mode == "dark" else (20, 40, 65, 85)
    suggestions = []
    seen = set()
    for name, colour in families:
        for tone in tones:
            value = hct_hex(colour.hue, max(20, min(colour.chroma, 55)), tone)
            if value not in seen:
                suggestions.append((f"{name} · tone {tone}", value))
                seen.add(value)
    for tone in tones:
        value = hct_hex(families[0][1].hue, 4, tone)
        if value not in seen:
            suggestions.append((f"Neutral · tone {tone}", value))
            seen.add(value)
    return suggestions


def harmonize(palette: dict[str, str], harmony: str, mode: str,
              clusters: list[Hct] | None = None) -> dict[str, str]:
    result = dict(palette)
    base = Hct.from_int(int(result["primary"], 16) | 0xff000000)
    h = base.hue
    candidates = clusters or []
    vivid = max(candidates, key=lambda c: c.chroma, default=base)
    def distance(a, b):
        return abs((a - b + 180) % 360 - 180)
    contrasting = max(candidates, key=lambda c: distance(c.hue, h) * c.chroma,
                      default=None)
    distant = contrasting.hue if contrasting and distance(contrasting.hue, h) >= 70 else h + 180
    warm = min(candidates, key=lambda c: distance(c.hue, 80), default=None)
    gold = warm.hue if warm and distance(warm.hue, 80) <= 45 else 80
    gold_chroma = 36 if warm and distance(warm.hue, 80) <= 45 else 18
    recipes = {
        "Editorial Mono": ((h, 34), (h + 8, 12), (distant, 24), (h, 3)),
        "Digital Accent": ((vivid.hue, 56), (h, 22), (vivid.hue + 120, 28), (h, 5)),
        "Gallery Contrast": ((h, 42), (distant, 26), (h + 30, 14), (h, 1)),
        "Illuminated Manuscript": ((h, 42), (gold, 38), (h + 155, 25), (75, 7)),
        "Cathedral Glass": ((vivid.hue, 55), (distant, 50), ((vivid.hue + distant) / 2, 35), (h, 4)),
        "Heraldic Banner": ((h, 52), (h + 180, 42), (gold, gold_chroma), (h, 5)),
        "Acid Orchid": ((vivid.hue + 150, 55), (vivid.hue, 32), (vivid.hue + 300, 45), (vivid.hue + 180, 5)),
        "Glitch Duotone": ((h, 48), (h + 175, 50), (h + 185, 25), (h + 90, 7)),
        "Candy Brutalism": ((vivid.hue, 60), (distant, 52 if mode == "dark" else 38),
                             (vivid.hue + 225, 44 if mode == "dark" else 30), (h, 3)),
    }
    primary, secondary, tertiary, surface = recipes[harmony]
    accent_tone = 78 if mode == "dark" else 40
    for role, (hue, chroma) in zip(("primary", "secondary", "tertiary"),
                                    (primary, secondary, tertiary)):
        colour = hct_hex(hue, chroma, accent_tone)
        result[role] = colour
        result[role + "Container"] = hct_hex(hue, chroma * .6, 28 if mode == "dark" else 90)
        result["on" + role.title()] = "000000" if contrast_ratio(colour, "000000") >= 4.5 else "ffffff"
        container = result[role + "Container"]
        result["on" + role.title() + "Container"] = "000000" if contrast_ratio(container, "000000") >= 4.5 else "ffffff"
    surface_hue, surface_chroma = surface
    result["surface"] = hct_hex(surface_hue, surface_chroma, 9 if mode == "dark" else 97)
    result["surfaceContainer"] = hct_hex(surface_hue, surface_chroma + 2, 15 if mode == "dark" else 92)
    result["onSurface"] = hct_hex(surface_hue, 2, 92 if mode == "dark" else 12)
    if contrast_ratio(result["surface"], result["onSurface"]) < 4.5:
        result["onSurface"] = "ffffff" if mode == "dark" else "000000"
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


def export_palette(path: Path, image: Path | None, mode: str, variant: str,
                   colours: dict[str, str], recipe: str | None = None,
                   custom_colours: list[str] | None = None,
                   mix_strokes: list[tuple[str, float, float]] | None = None):
    payload = {"image": str(image) if image else None, "mode": mode, "variant": variant,
               "recipe": recipe, "colours": colours,
               "custom_colours": custom_colours or [], "mix_strokes": mix_strokes or []}
    path.write_text(json.dumps(payload, indent=2) + "\n")


def load_palette(path: Path) -> dict:
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("Palette file is too large")
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError("Palette JSON must be an object")
    if data.get("mode") not in ("dark", "light") or data.get("variant") not in VARIANTS:
        raise ValueError("Unsupported mode or Material style")
    recipe = data.get("recipe") or "Digital Accent"
    if recipe not in HARMONIES:
        raise ValueError("Unsupported colour recipe")
    colours = data.get("colours")
    if not isinstance(colours, dict) or len(colours) > 512:
        raise ValueError("Invalid colours")
    required = {"primary", "secondary", "tertiary", "surface", "onSurface", "onPrimary"}
    if not required <= colours.keys():
        raise ValueError("Palette is missing required colour roles")
    for name, value in colours.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,79}", name):
            raise ValueError("Invalid colour role name")
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{6}", value):
            raise ValueError(f"Invalid HEX colour for {name}")
    custom = data.get("custom_colours", [])
    if not isinstance(custom, list) or len(custom) > 256:
        raise ValueError("Invalid My palette colours")
    if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{6}", value) for value in custom):
        raise ValueError("Invalid HEX colour in My palette")
    strokes = data.get("mix_strokes", [])
    if not isinstance(strokes, list) or len(strokes) > 64:
        raise ValueError("Invalid mixing board")
    for stroke in strokes:
        if (not isinstance(stroke, (list, tuple)) or len(stroke) != 3
                or not isinstance(stroke[0], str) or not re.fullmatch(r"[0-9a-fA-F]{6}", stroke[0])
                or any(isinstance(value, bool) or not isinstance(value, (int, float))
                       or not math.isfinite(value) or not 0 <= value <= 10000 for value in stroke[1:])):
            raise ValueError("Invalid colour spot in mixing board")
    image = data.get("image")
    if image is not None and not isinstance(image, str):
        raise ValueError("Invalid image path")
    return {"image": Path(image) if image else None, "mode": data["mode"],
            "variant": data["variant"], "recipe": recipe,
            "colours": {name: value.lower() for name, value in colours.items()},
            "custom_colours": list(dict.fromkeys(value.lower() for value in custom)),
            "mix_strokes": [(colour.lower(), float(x), float(y)) for colour, x, y in strokes]}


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
        self.dirty = False
        self.pending_change = None
        self.invalid_values = {}
        self.syncing_picker = False
        self.active_role = "primary"
        self.custom_colours = []
        self.syncing_scales = False
        self.mix_strokes = []
        self.mixed_colour = None
        self.dragged_stroke = None

    def do_activate(self):
        self.window = Gtk.ApplicationWindow(application=self, title="Linux Palette")
        self.window.set_default_size(1000, 690)
        css = Gtk.CssProvider()
        css.load_from_data(b"""
            window { background: #111719; color: #e5efed; }
            .hero { font-size: 24px; font-weight: 700; color: #e7f4f1; }
            .hint { color: #a5b9b4; }
            .palette-card { background: #1b2527; border: 1px solid #354447;
                            border-radius: 12px; padding: 6px; }
            .sidebar { background: #192224; border-radius: 16px; padding: 18px; }
            .step { font-size: 14px; font-weight: 700; color: #a6d9d1; }
            .apply-button { background: #a6d9d1; color: #102322; font-weight: 700; }
            .sample { border-radius: 16px; padding: 12px; }
            button { border-radius: 10px; padding: 8px 14px; }
            entry { border-radius: 8px; }
        """)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        outer.set_margin_top(12)
        outer.set_margin_bottom(12)
        outer.set_margin_start(12)
        outer.set_margin_end(12)
        self.window.set_child(outer)
        heading = Gtk.Label(label="Wallpaper → palette", xalign=0)
        heading.add_css_class("hero")
        outer.append(heading)
        hint = Gtk.Label(label="Pick an image, choose a style, then preview and export your palette.", xalign=0)
        hint.add_css_class("hint")
        outer.append(hint)
        self.hint = hint

        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18, vexpand=True)
        self.content = content
        content_scroll = Gtk.ScrolledWindow(vexpand=True)
        content_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        content_scroll.set_min_content_height(1)
        content_scroll.set_child(content)
        outer.append(content_scroll)
        sidebar_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.sidebar_panel = sidebar_panel
        sidebar_panel.add_css_class("sidebar")
        sidebar_panel.set_size_request(300, -1)
        sidebar_panel.set_hexpand(False)
        content.append(sidebar_panel)
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        sidebar.add_css_class("sidebar")
        sidebar_panel.append(sidebar)
        sidebar.append(Gtk.Label(label="1 · IMAGE", xalign=0, css_classes=["step"]))
        choose = Gtk.Button(label="Choose wallpaper image…")
        choose.connect("clicked", self.choose_image)
        sidebar.append(choose)
        self.path_label = Gtk.Label(label=self.image.name if self.image else "Choose an image", xalign=0)
        self.path_label.set_ellipsize(3)
        self.path_label.set_max_width_chars(34)
        self.path_label.set_tooltip_text(str(self.image) if self.image else "")
        sidebar.append(self.path_label)
        open_saved = Gtk.Button(label="Open saved palette JSON…")
        open_saved.connect("clicked", self.open_saved_palette)
        sidebar.append(open_saved)

        sidebar.append(Gtk.Separator())
        sidebar.append(Gtk.Label(label="2 · CHOOSE A LOOK", xalign=0, css_classes=["step"]))
        sidebar.append(Gtk.Label(label="Colour from photo", xalign=0))
        self.seed_picker = Gtk.DropDown.new_from_strings([name for name, _ in self.seeds])
        self.seed_picker.connect("notify::selected", self.request_refresh)
        sidebar.append(self.seed_picker)
        self.variant = Gtk.DropDown.new_from_strings(VARIANTS)
        self.variant.connect("notify::selected", self.request_refresh)
        self.mode = Gtk.DropDown.new_from_strings(("dark", "light"))
        self.mode.set_selected(0)
        self.mode.connect("notify::selected", self.request_refresh)
        self.harmony_index = 1
        self.harmony_picker = Gtk.DropDown.new_from_strings(
            [f"{group} · {name}" for group, name in zip(RECIPE_GROUPS, HARMONIES)])
        self.harmony_picker.set_selected(1)
        self.harmony_picker.connect("notify::selected", self.choose_harmony)
        sidebar.append(self.harmony_picker)
        self.recipe_hint = Gtk.Label(xalign=0, wrap=True, css_classes=["hint"])
        sidebar.append(self.recipe_hint)
        sidebar.append(Gtk.Label(label="Dark or light", xalign=0))
        sidebar.append(self.mode)
        advanced = Gtk.Expander(label="Advanced · Material style")
        advanced.set_child(self.variant)
        sidebar.append(advanced)
        sidebar.append(Gtk.Separator())
        sidebar.append(Gtk.Label(label="3 · MAKE IT YOURS", xalign=0, css_classes=["step"]))
        self.edit_mode = Gtk.ToggleButton(label="Fine tune colours…")
        self.edit_mode.connect("toggled", self.toggle_edit)
        sidebar.append(self.edit_mode)
        self.show_all = Gtk.CheckButton(label="Show all colour roles")
        self.show_all.connect("toggled", self.render_swatches)
        self.show_all.set_visible(False)
        sidebar.append(self.show_all)
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.append(actions)
        export = Gtk.Button(label="Export palette JSON…", hexpand=True)
        export.add_css_class("apply-button")
        export.connect("clicked", self.export)
        actions.append(export)
        apply = Gtk.Button(label="Apply to Caelestia")
        apply.connect("clicked", self.apply)
        apply.set_sensitive(importlib.util.find_spec("caelestia") is not None)
        apply.set_tooltip_text("Requires caelestia-cli" if not apply.get_sensitive() else "Apply to the current Caelestia desktop")
        actions.append(apply)
        self.status = Gtk.Label(xalign=0, wrap=True)
        outer.append(self.status)

        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, hexpand=True)
        self.main = main
        content.append(main)
        self.main_heading = Gtk.Label(label="Preview", xalign=0, css_classes=["step"])
        main.append(self.main_heading)
        self.sample = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.sample.add_css_class("sample")
        self.sample.add_css_class("theme-sample")
        self.sample_provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self.sample_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        self.sample_title = Gtk.Label(label="A preview of your theme", xalign=0)
        self.sample_body = Gtk.Label(label="Readable text on the selected surface", xalign=0)
        self.sample_button = Gtk.Label(label="Primary action", xalign=0)
        self.sample_title.add_css_class("theme-title")
        self.sample_body.add_css_class("theme-body")
        self.sample_button.add_css_class("theme-button")
        for item in (self.sample_title, self.sample_body, self.sample_button):
            self.sample.append(item)
        main.append(self.sample)
        self.contrast = Gtk.Label(xalign=0)
        main.append(self.contrast)
        self.suggestion_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.suggestion_label = Gtk.Label(xalign=0, css_classes=["step"])
        self.suggestion_panel.append(self.suggestion_label)
        self.suggestion_grid = Gtk.FlowBox(column_spacing=4, row_spacing=4,
            selection_mode=Gtk.SelectionMode.NONE)
        self.suggestion_grid.set_min_children_per_line(6)
        self.suggestion_grid.set_max_children_per_line(8)
        self.suggestion_panel.append(self.suggestion_grid)
        self.suggestion_panel.set_visible(False)
        main.append(self.suggestion_panel)
        self.mix_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.mix_panel.append(Gtk.Label(label="Mixing board", xalign=0, css_classes=["step"]))
        self.mix_panel.append(Gtk.Label(label="Drag colours here. Move spots to mix; click the blend to sample.",
            xalign=0, wrap=True, css_classes=["hint"]))
        self.mix_canvas = Gtk.DrawingArea()
        self.mix_canvas.set_content_height(210)
        self.mix_canvas.set_hexpand(True)
        self.mix_canvas.set_draw_func(self.draw_mix_canvas)
        drop = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.COPY)
        drop.connect("drop", self.drop_mix_colour)
        self.mix_canvas.add_controller(drop)
        click = Gtk.GestureClick()
        click.connect("pressed", self.sample_mix_colour)
        self.mix_canvas.add_controller(click)
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self.mix_drag_begin)
        drag.connect("drag-update", self.mix_drag_update)
        drag.connect("drag-end", self.mix_drag_end)
        self.mix_canvas.add_controller(drag)
        self.mix_panel.append(self.mix_canvas)
        mix_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.mix_result = Gtk.Label(label="Click a blend to sample", xalign=0, hexpand=True)
        mix_actions.append(self.mix_result)
        assign_mix = Gtk.Button(label="Assign to role")
        assign_mix.connect("clicked", self.assign_mixed_colour)
        mix_actions.append(assign_mix)
        save_mix = Gtk.Button(label="Keep colour")
        save_mix.connect("clicked", self.save_mixed_colour)
        mix_actions.append(save_mix)
        clear_mix = Gtk.Button(label="Clear board")
        clear_mix.connect("clicked", self.clear_mix_board)
        mix_actions.append(clear_mix)
        self.mix_panel.append(mix_actions)
        self.mix_panel.set_visible(False)
        main.append(self.mix_panel)
        self.custom_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.custom_panel.append(Gtk.Label(label="My palette · add any colours", xalign=0, css_classes=["step"]))
        custom_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.custom_picker = Gtk.ColorDialogButton.new(Gtk.ColorDialog())
        self.custom_picker.set_tooltip_text("Choose a colour to add")
        custom_actions.append(self.custom_picker)
        add_colour = Gtk.Button(label="Add chosen colour")
        add_colour.connect("clicked", self.add_custom_colour)
        custom_actions.append(add_colour)
        self.custom_panel.append(custom_actions)
        self.custom_grid = Gtk.FlowBox(column_spacing=4, row_spacing=4,
            selection_mode=Gtk.SelectionMode.NONE)
        self.custom_grid.set_min_children_per_line(4)
        self.custom_grid.set_max_children_per_line(8)
        self.custom_panel.append(self.custom_grid)
        self.custom_panel.append(Gtk.Label(label="Tune selected role", xalign=0, css_classes=["step"]))
        self.hct_scales = {}
        for label, maximum in (("Hue", 360), ("Chroma", 150), ("Tone", 100)):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.append(Gtk.Label(label=label, width_chars=7, xalign=0))
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, maximum, 1)
            scale.set_hexpand(True)
            scale.set_draw_value(True)
            scale.connect("value-changed", self.hct_changed)
            row.append(scale)
            self.custom_panel.append(row)
            self.hct_scales[label] = scale
        self.custom_panel.set_visible(False)
        main.append(self.custom_panel)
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
        self.swatches = Gtk.FlowBox(column_spacing=12, row_spacing=12, selection_mode=Gtk.SelectionMode.NONE)
        self.swatches.set_valign(Gtk.Align.START)
        self.swatches.set_vexpand(False)
        main.append(self.swatches)
        self.edits = {}
        self.refresh()
        self.window.present()
        GLib.timeout_add(250, self.update_layout)

    def update_layout(self):
        narrow = self.window.get_width() < 800
        if narrow != getattr(self, "last_narrow", None):
            self.content.set_orientation(Gtk.Orientation.VERTICAL if narrow else Gtk.Orientation.HORIZONTAL)
            self.content.reorder_child_after(self.main if narrow else self.sidebar_panel, None)
            self.image_frame.set_visible(not narrow and not self.edit_mode.get_active())
            self.hint.set_visible(not narrow)
            self.last_narrow = narrow
        return True

    def choose_image(self, *_):
        dialog = Gtk.FileDialog(title="Choose wallpaper")
        dialog.open(self.window, None, self.image_chosen)

    def open_saved_palette(self, *_):
        dialog = Gtk.FileDialog(title="Open palette JSON")
        dialog.open(self.window, None, self.saved_palette_chosen)

    def saved_palette_chosen(self, dialog, result):
        try:
            path = Path(dialog.open_finish(result).get_path())
            data = load_palette(path)
            self.confirm_discard(lambda: self.restore_palette(data, path))
        except GLib.Error:
            pass
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.status.set_text(f"Cannot open palette: {exc}")

    def restore_palette(self, data: dict, path: Path):
        image = data["image"]
        source_missing = bool(image) and not image.is_file()
        if image is not None and image.is_file():
            try:
                self.seeds = image_seeds(image)
                self.image = image
            except (OSError, ValueError):
                source_missing = True
        self.restoring = True
        self.seed_picker.set_model(Gtk.StringList.new([name for name, _ in self.seeds]))
        self.seed_picker.set_selected(0)
        self.mode.set_selected(0 if data["mode"] == "dark" else 1)
        self.variant.set_selected(VARIANTS.index(data["variant"]))
        self.harmony_index = HARMONIES.index(data["recipe"])
        self.harmony_picker.set_selected(self.harmony_index)
        self.restoring = False
        self.palette = data["colours"]
        self.custom_colours = data["custom_colours"]
        self.mix_strokes = data["mix_strokes"]
        self.mixed_colour = None
        self.mix_result.set_text("Click a blend to sample")
        self.mix_canvas.queue_draw()
        self.invalid_values.clear()
        self.dirty = False
        self.last_selection = (0, self.variant.get_selected(), self.mode.get_selected(), self.harmony_index)
        self.path_label.set_text(self.image.name if self.image else "Choose an image")
        self.path_label.set_tooltip_text(str(self.image) if self.image else "")
        if self.image:
            self.preview.set_file(Gio.File.new_for_path(str(self.image)))
        self.recipe_hint.set_text(RECIPE_HINTS[self.harmony_index])
        self.render_suggestions()
        self.render_swatches()
        self.update_sample()
        self.status.set_text(f"Opened {path.name}. Source image unavailable; choose a new image before generating another recipe."
            if source_missing else f"Opened {path.name}. Ready to edit or export.")

    def image_chosen(self, dialog, result):
        try:
            image = Path(dialog.open_finish(result).get_path())
            seeds = image_seeds(image)
            def change():
                self.image, self.seeds = image, seeds
                self.restoring = True
                self.seed_picker.set_model(Gtk.StringList.new([name for name, _ in self.seeds]))
                self.seed_picker.set_selected(0)
                self.restoring = False
                self.path_label.set_text(image.name)
                self.path_label.set_tooltip_text(str(image))
                self.refresh()
            self.confirm_discard(change)
        except GLib.Error:
            pass
        except (OSError, ValueError) as exc:
            self.status.set_text(f"Cannot read image: {exc}")

    def confirm_discard(self, action):
        if not self.dirty:
            action()
            return
        dialog = Gtk.AlertDialog(message="Discard your colour edits?",
            detail="Changing the image, recipe or loaded palette will replace your edits.",
            buttons=["Keep editing", "Discard edits"], cancel_button=0, default_button=0)
        dialog.choose(self.window, None, lambda d, result: self.discard_chosen(d, result, action))

    def discard_chosen(self, dialog, result, action):
        try:
            if dialog.choose_finish(result) == 1:
                self.dirty = False
                action()
        except GLib.Error:
            pass

    def request_refresh(self, *_):
        if getattr(self, "restoring", False):
            return
        selection = (self.seed_picker.get_selected(), self.variant.get_selected(), self.mode.get_selected(), self.harmony_index)
        previous = getattr(self, "last_selection", selection)
        if self.dirty:
            self.restoring = True
            self.seed_picker.set_selected(previous[0])
            self.variant.set_selected(previous[1])
            self.mode.set_selected(previous[2])
            self.harmony_index = previous[3]
            self.harmony_picker.set_selected(previous[3])
            self.restoring = False
            def change():
                self.restoring = True
                self.seed_picker.set_selected(selection[0])
                self.variant.set_selected(selection[1])
                self.mode.set_selected(selection[2])
                self.harmony_index = selection[3]
                self.harmony_picker.set_selected(selection[3])
                self.restoring = False
                self.refresh()
            self.confirm_discard(change)
        else:
            self.refresh()

    def refresh(self, *_):
        try:
            variant = VARIANTS[self.variant.get_selected()]
            mode = ("dark", "light")[self.mode.get_selected()]
            base = palette_for(self.image, variant, mode, self.seeds[self.seed_picker.get_selected()][1])
            clusters = [colour for _, colour in self.seeds if colour is not None]
            self.palette = harmonize(base, HARMONIES[self.harmony_index], mode, clusters)
            self.dirty = False
            self.invalid_values.clear()
            self.last_selection = (self.seed_picker.get_selected(), self.variant.get_selected(), self.mode.get_selected(), self.harmony_index)
            self.preview.set_file(Gio.File.new_for_path(str(self.image)))
            self.recipe_hint.set_text(RECIPE_HINTS[self.harmony_index])
            self.render_suggestions()
            self.render_swatches()
            self.update_sample()
            self.status.set_text("Preview only. Export JSON or apply to Caelestia.")
        except Exception as exc:
            self.palette = None
            self.status.set_text(f"Preview failed: {exc}")

    def update_sample(self):
        if not self.palette:
            return
        surface = self.palette["surface"]
        foreground = self.palette["onSurface"]
        primary = self.palette["primary"]
        on_primary = self.palette["onPrimary"]
        self.sample_provider.load_from_data((
            f".theme-sample {{ background: #{surface}; }}"
            f".theme-title {{ color: #{foreground}; font-weight: 700; font-size: 17px; }}"
            f".theme-body {{ color: #{foreground}; }}"
            f".theme-button {{ background: #{primary}; color: #{on_primary}; padding: 8px; border-radius: 8px; }}"
        ).encode())
        self.contrast.set_text(f"Text contrast {contrast_ratio(surface, foreground):.1f}:1 · Button contrast {contrast_ratio(primary, on_primary):.1f}:1")

    def render_swatches(self, *_):
        if self.palette is None:
            return
        while child := self.swatches.get_first_child():
            self.swatches.remove(child)
        self.edits = {}
        names = (sorted(self.palette) if self.show_all.get_active() else SWATCHES) if self.edit_mode.get_active() else ("primary", "secondary", "tertiary", "surface", "onSurface")
        if self.active_role not in names:
            self.active_role = names[0]
        for name in names:
            colour = self.palette[name]
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            box.add_css_class("palette-card")
            box.set_valign(Gtk.Align.START)
            paint = Gtk.DrawingArea()
            paint.set_size_request(105, 42)
            rgba = Gdk.RGBA()
            rgba.parse("#" + colour)
            paint.set_draw_func(lambda _a, cr, w, h, c=rgba: (cr.set_source_rgba(c.red, c.green, c.blue, c.alpha), cr.rectangle(0, 0, w, h), cr.fill()))
            paint.set_visible(not self.edit_mode.get_active())
            box.append(paint)
            role_button = Gtk.Button(label=name)
            role_button.set_has_frame(False)
            role_button.connect("clicked", self.select_role, name)
            box.append(role_button)
            picker = Gtk.ColorDialogButton.new(Gtk.ColorDialog())
            picker.set_rgba(rgba)
            picker.set_size_request(105, 42)
            picker.set_tooltip_text(f"Pick {name} colour")
            picker.set_visible(self.edit_mode.get_active())
            box.append(picker)
            entry = Gtk.Entry(text=self.invalid_values.get(name, "#" + colour))
            entry.set_width_chars(9)
            entry.connect("changed", self.edit_colour, name, paint, picker)
            focus = Gtk.EventControllerFocus()
            focus.connect("enter", lambda _focus, role=name: self.select_role(None, role))
            entry.add_controller(focus)
            entry.set_visible(self.edit_mode.get_active())
            picker.connect("notify::rgba", self.picker_changed, entry)
            if name in self.invalid_values:
                entry.add_css_class("error")
            box.append(entry)
            self.edits[name] = entry
            self.swatches.insert(box, -1)
        self.select_role(None, self.active_role)

    def toggle_edit(self, *_):
        editing = self.edit_mode.get_active()
        self.suggestion_panel.set_visible(editing)
        self.mix_panel.set_visible(editing)
        self.custom_panel.set_visible(editing)
        self.show_all.set_visible(editing)
        self.image_frame.set_visible(not editing)
        self.main_heading.set_text("Fine tune each colour" if editing else "Preview")
        self.palette_heading.set_text("Pick a colour or edit its HEX value" if editing else "Palette colours")
        self.edit_mode.set_label("← Back to preview" if editing else "Fine tune colours…")
        self.render_swatches()

    def select_role(self, _button, role):
        self.active_role = role
        self.suggestion_label.set_text(f"Suggested colours for {role} · choose one below")
        self.update_hct_scales()
        self.render_custom_colours()

    def update_hct_scales(self):
        if not self.palette or self.active_role not in self.palette:
            return
        colour = Hct.from_int(0xff000000 | int(self.palette[self.active_role], 16))
        self.syncing_scales = True
        for label, value in (("Hue", colour.hue), ("Chroma", colour.chroma), ("Tone", colour.tone)):
            self.hct_scales[label].set_value(value)
        self.syncing_scales = False

    def hct_changed(self, *_):
        if self.syncing_scales or not self.edit_mode.get_active():
            return
        entry = self.edits.get(self.active_role)
        if entry is not None:
            entry.set_text("#" + hct_hex(self.hct_scales["Hue"].get_value(),
                self.hct_scales["Chroma"].get_value(), self.hct_scales["Tone"].get_value()))

    def add_custom_colour(self, *_):
        rgba = self.custom_picker.get_rgba()
        value = "".join(f"{round(channel * 255):02x}" for channel in (rgba.red, rgba.green, rgba.blue))
        if value not in self.custom_colours:
            self.custom_colours.append(value)
            self.dirty = True
            self.render_custom_colours()

    def remove_custom_colour(self, _button, colour):
        self.custom_colours.remove(colour)
        self.dirty = True
        self.render_custom_colours()

    def render_custom_colours(self):
        while child := self.custom_grid.get_first_child():
            self.custom_grid.remove(child)
        for colour in self.custom_colours:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            choose = Gtk.Button(label="■")
            choose.set_tooltip_text(f"Assign #{colour} to {self.active_role}")
            rgba = Gdk.RGBA()
            rgba.parse("#" + colour)
            paint = Gtk.DrawingArea()
            paint.set_size_request(28, 28)
            paint.set_draw_func(lambda _a, cr, w, h, c=rgba: (cr.set_source_rgba(c.red, c.green, c.blue, 1), cr.rectangle(0, 0, w, h), cr.fill()))
            choose.set_child(paint)
            choose.connect("clicked", self.choose_suggestion, colour)
            self.attach_colour_drag(choose, colour)
            row.append(choose)
            remove = Gtk.Button(label="×")
            remove.set_tooltip_text(f"Remove #{colour} from My palette")
            remove.connect("clicked", self.remove_custom_colour, colour)
            row.append(remove)
            self.custom_grid.insert(row, -1)

    def render_suggestions(self):
        while child := self.suggestion_grid.get_first_child():
            self.suggestion_grid.remove(child)
        if not self.palette:
            return
        mode = ("dark", "light")[self.mode.get_selected()]
        for label, colour in suggested_colours(self.palette, self.seeds, mode):
            button = Gtk.Button()
            button.set_size_request(34, 34)
            button.set_tooltip_text(f"{label}: #{colour}")
            paint = Gtk.DrawingArea()
            paint.set_size_request(26, 26)
            rgba = Gdk.RGBA()
            rgba.parse("#" + colour)
            paint.set_draw_func(lambda _a, cr, w, h, c=rgba: (cr.set_source_rgba(c.red, c.green, c.blue, 1), cr.rectangle(0, 0, w, h), cr.fill()))
            button.set_child(paint)
            button.connect("clicked", self.choose_suggestion, colour)
            self.attach_colour_drag(button, colour)
            self.suggestion_grid.insert(button, -1)
        self.select_role(None, self.active_role)

    def choose_suggestion(self, _button, colour):
        entry = self.edits.get(self.active_role)
        if entry is not None:
            entry.set_text("#" + colour)

    def attach_colour_drag(self, button, colour):
        source = Gtk.DragSource()
        source.set_actions(Gdk.DragAction.COPY)
        source.connect("prepare", lambda *_args, value=colour: Gdk.ContentProvider.new_for_value("#" + value))
        button.add_controller(source)

    def drop_mix_colour(self, _target, value, x, y):
        if (not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value)
                or len(self.mix_strokes) >= 64):
            return False
        self.mix_strokes.append((value[1:].lower(), float(x), float(y)))
        self.dirty = True
        self.mix_canvas.queue_draw()
        return True

    def draw_mix_canvas(self, _area, cr, width, height):
        step = 7
        for y in range(0, height, step):
            for x in range(0, width, step):
                colour = mixed_colour(self.mix_strokes, x + step/2, y + step/2) or MIX_BACKGROUND
                cr.set_source_rgb(*(int(colour[i:i+2], 16)/255 for i in (0, 2, 4)))
                cr.rectangle(x, y, step, step)
                cr.fill()
        cr.set_source_rgb(.34, .42, .42)
        cr.set_line_width(2)
        cr.rectangle(1, 1, width-2, height-2)
        cr.stroke()
        for _colour, x, y in self.mix_strokes:
            cr.set_source_rgba(.15, .2, .2, .7)
            cr.arc(x, y, 3, 0, 6.2832)
            cr.fill()

    def mix_drag_begin(self, _gesture, x, y):
        nearest = min(range(len(self.mix_strokes)),
            key=lambda i: (self.mix_strokes[i][1]-x)**2 + (self.mix_strokes[i][2]-y)**2,
            default=None)
        if nearest is not None:
            colour, px, py = self.mix_strokes[nearest]
            if (px-x)**2 + (py-y)**2 <= 30**2:
                self.dragged_stroke = (nearest, px, py)

    def mix_drag_update(self, _gesture, dx, dy):
        if self.dragged_stroke is None:
            return
        index, px, py = self.dragged_stroke
        colour = self.mix_strokes[index][0]
        x = max(0, min(self.mix_canvas.get_width(), px + dx))
        y = max(0, min(self.mix_canvas.get_height(), py + dy))
        self.mix_strokes[index] = (colour, x, y)
        self.dirty = True
        self.mix_canvas.queue_draw()

    def mix_drag_end(self, *_):
        self.dragged_stroke = None

    def sample_mix_colour(self, _gesture, _presses, x, y):
        colour = mixed_colour(self.mix_strokes, x, y)
        if colour:
            self.mixed_colour = colour
            self.mix_result.set_text(f"Mixed #{colour} · for {self.active_role}")

    def assign_mixed_colour(self, *_):
        if self.mixed_colour:
            self.choose_suggestion(None, self.mixed_colour)

    def save_mixed_colour(self, *_):
        if self.mixed_colour and self.mixed_colour not in self.custom_colours:
            self.custom_colours.append(self.mixed_colour)
            self.dirty = True
            self.render_custom_colours()

    def clear_mix_board(self, *_):
        if self.mix_strokes:
            self.mix_strokes.clear()
            self.mixed_colour = None
            self.mix_result.set_text("Click a blend to sample")
            self.dirty = True
            self.mix_canvas.queue_draw()

    def choose_harmony(self, *_):
        if getattr(self, "restoring", False):
            return
        self.harmony_index = self.harmony_picker.get_selected()
        self.request_refresh()

    def picker_changed(self, picker, _param, entry):
        if self.syncing_picker:
            return
        rgba = picker.get_rgba()
        value = "#" + "".join(f"{round(channel * 255):02x}" for channel in (rgba.red, rgba.green, rgba.blue))
        entry.set_text(value)

    def edit_colour(self, entry, name, paint, picker):
        value = entry.get_text().lstrip("#")
        if not re.fullmatch(r"[0-9a-fA-F]{6}", value):
            entry.add_css_class("error")
            self.invalid_values[name] = entry.get_text()
            self.dirty = True
            return
        entry.remove_css_class("error")
        self.invalid_values.pop(name, None)
        self.palette[name] = value.lower()
        self.dirty = True
        self.update_sample()
        if name == self.active_role and not self.syncing_scales:
            self.update_hct_scales()
        rgba = Gdk.RGBA()
        rgba.parse("#" + value)
        self.syncing_picker = True
        picker.set_rgba(rgba)
        self.syncing_picker = False
        paint.set_draw_func(lambda _a, cr, w, h, c=rgba: (cr.set_source_rgba(c.red, c.green, c.blue, c.alpha), cr.rectangle(0, 0, w, h), cr.fill()))
        paint.queue_draw()

    def apply(self, *_):
        if self.palette is None:
            self.status.set_text("Generate a valid preview first.")
            return
        if self.invalid_values:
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
        if self.palette is None or self.invalid_values:
            self.status.set_text("Generate a palette and fix HEX values first.")
            return
        self.export_snapshot = (self.image, ("dark", "light")[self.mode.get_selected()],
            VARIANTS[self.variant.get_selected()], dict(self.palette), HARMONIES[self.harmony_index],
            list(self.custom_colours), list(self.mix_strokes))
        dialog = Gtk.FileDialog(title="Export palette", initial_name="palette.json")
        dialog.save(self.window, None, self.export_chosen)

    def export_chosen(self, dialog, result):
        try:
            path = Path(dialog.save_finish(result).get_path())
            export_palette(path, *self.export_snapshot)
            current = (self.image, ("dark", "light")[self.mode.get_selected()],
                VARIANTS[self.variant.get_selected()], self.palette,
                HARMONIES[self.harmony_index], self.custom_colours, self.mix_strokes)
            if current == self.export_snapshot:
                self.dirty = False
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
