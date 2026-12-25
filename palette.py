#!/usr/bin/env python3
"""Preview wallpaper palettes and apply one through Caelestia's theme API."""

import json
import configparser
import hashlib
import importlib.util
import math
from functools import lru_cache
import os
import re
from pathlib import Path
import shutil
import subprocess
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
HARMONIES = ("Editorial Mono", "Gallery Contrast", "Metallic Paper", "Heatwave", "Duotone Glitch", "Wallpaper Mosaic", "Split Complement", "Balanced Triangle", "Signal Point")
RECIPE_HINTS = (
    "One hue, ordered by tone.", "Neutral canvas with a single contrast accent.",
    "Warm paper, ink and restrained gold.", "Nearby hues with a tonal rhythm.",
    "Opposing hues with split lightness.", "Several restrained colours from the wallpaper.",
    "One base hue and two split complements.", "Three balanced hues with one lead accent.",
    "One vivid accent on a quiet surface.",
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


def blend_hex(first: str, second: str, ratio: float) -> str:
    if not 0 <= ratio <= 1:
        raise ValueError("Mix ratio must be between 0 and 1")
    if ratio == 0:
        return first.lower()
    if ratio == 1:
        return second.lower()
    a, b = _oklab(first), _oklab(second)
    return _from_oklab(*(a[i]*(1-ratio) + b[i]*ratio for i in range(3)))


def triangle_mix(colours, weights):
    if len(colours) != 3 or len(weights) != 3 or min(weights) < 0:
        raise ValueError("Triangle requires three colours and nonnegative weights")
    total = sum(weights)
    if total <= 0:
        raise ValueError("Triangle weights must have a positive sum")
    for colour, weight in zip(colours, weights):
        if weight == total:
            return colour.lower()
    labs = [_oklab(colour) for colour in colours]
    return _from_oklab(*(sum(weights[j] * labs[j][i] for j in range(3)) / total for i in range(3)))


def kde_scheme(colours: dict[str, str], scheme_id: str) -> str:
    def rgb(role):
        value = colours[role]
        return ",".join(str(int(value[i:i + 2], 16)) for i in (0, 2, 4))
    sections = {
        "General": {"Name": scheme_id, "ColorScheme": scheme_id},
        "Colors:Window": {"BackgroundNormal": rgb("surface"), "ForegroundNormal": rgb("onSurface"),
                          "DecorationFocus": rgb("primary"), "DecorationHover": rgb("secondary")},
        "Colors:View": {"BackgroundNormal": rgb("surface"), "BackgroundAlternate": rgb("surfaceContainer"),
                        "ForegroundNormal": rgb("onSurface"), "ForegroundLink": rgb("primary")},
        "Colors:Button": {"BackgroundNormal": rgb("surfaceContainer"), "ForegroundNormal": rgb("onSurface")},
        "Colors:Selection": {"BackgroundNormal": rgb("primary"), "ForegroundNormal": rgb("onPrimary")},
        "Colors:Tooltip": {"BackgroundNormal": rgb("surfaceContainerHigh"), "ForegroundNormal": rgb("onSurface")},
        "WM": {"activeBackground": rgb("primary"), "activeForeground": rgb("onPrimary"),
               "inactiveBackground": rgb("surfaceContainer"), "inactiveForeground": rgb("onSurface")},
    }
    return "\n".join(f"[{section}]\n" + "\n".join(f"{key}={value}" for key, value in entries.items())
                     for section, entries in sections.items()) + "\n"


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
    # Previewed recipes: hue, chroma, light tone, dark tone.
    recipes = {
        "Editorial Mono": ((h, 10, 28, 84), (h + 4, 5, 52, 62), (h - 4, 12, 72, 42), (h, 2, 98, 8)),
        "Gallery Contrast": ((h, 4, 10, 91), (distant, 65, 80, 35), (h + 30, 3, 55, 70), (h, 0, 99, 3)),
        "Metallic Paper": ((h, 24, 30, 76), (gold, 32, 58, 68), (h + 155, 24, 42, 58), (75, 10, 95, 16)),
        "Heatwave": ((h, 52, 28, 78), (h - 55, 42, 65, 55), (h + 55, 38, 82, 42), (h + 8, 5, 97, 11)),
        "Duotone Glitch": ((h, 48, 34, 78), (h + 180, 50, 74, 48), (h + 90, 10, 20, 88), (h + 90, 8, 96, 8)),
        "Wallpaper Mosaic": ((vivid.hue, 48, 42, 72), (distant, 32, 68, 48), (gold, 28, 58, 70), (h, 18, 86, 27)),
        "Split Complement": ((h, 60, 28, 82), (h + 150, 55, 78, 42), (h - 150, 42, 48, 70), (h + 150, 10, 94, 17)),
        "Balanced Triangle": ((h, 65, 60, 55), (h + 120, 55, 30, 80), (h + 240, 55, 82, 35), (h + 240, 14, 91, 20)),
        "Signal Point": ((vivid.hue, 72, 52, 76), (h, 8, 42, 70), (vivid.hue + 18, 22, 64, 58), (h, 0, 99, 4)),
    }
    primary, secondary, tertiary, surface = recipes[harmony]
    for role, (hue, chroma, light_tone, dark_tone) in zip(("primary", "secondary", "tertiary"),
                                    (primary, secondary, tertiary)):
        colour = hct_hex(hue, chroma, dark_tone if mode == "dark" else light_tone)
        result[role] = colour
        result[role + "Container"] = hct_hex(hue, chroma * .6, 28 if mode == "dark" else 90)
        result["on" + role.title()] = "000000" if contrast_ratio(colour, "000000") >= 4.5 else "ffffff"
        container = result[role + "Container"]
        result["on" + role.title() + "Container"] = "000000" if contrast_ratio(container, "000000") >= 4.5 else "ffffff"
    surface_hue, surface_chroma, light_surface_tone, dark_surface_tone = surface
    surface_tone = dark_surface_tone if mode == "dark" else light_surface_tone
    result["surface"] = hct_hex(surface_hue, surface_chroma, surface_tone)
    result["surfaceContainer"] = hct_hex(surface_hue, surface_chroma + 2, min(99, surface_tone + (6 if mode == "dark" else -5)))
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
                   mix_strokes: list[tuple[str, float, float]] | None = None,
                   triangle: dict | None = None):
    payload = {"image": str(image) if image else None, "mode": mode, "variant": variant,
               "recipe": recipe, "colours": colours,
               "custom_colours": custom_colours or [], "mix_strokes": mix_strokes or [],
               "triangle": triangle}
    path.write_text(json.dumps(payload, indent=2) + "\n")


def load_palette(path: Path) -> dict:
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("Palette file is too large")
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError("Palette JSON must be an object")
    if data.get("mode") not in ("dark", "light") or data.get("variant") not in VARIANTS:
        raise ValueError("Unsupported mode or Material style")
    recipe = data.get("recipe") or "Signal Point"
    legacy_recipes = {
        "Digital Accent": "Signal Point",
        "Điểm Tín Hiệu": "Signal Point",
        "Illuminated Manuscript": "Metallic Paper",
        "Giấy Kim Loại": "Metallic Paper",
        "Cathedral Glass": "Wallpaper Mosaic",
        "Dải Nhiệt": "Heatwave",
        "Heraldic Banner": "Split Complement",
        "Acid Orchid": "Balanced Triangle",
        "Glitch Duotone": "Duotone Glitch",
        "Nhiễu Hai Màu": "Duotone Glitch",
        "Tam Giác Cân": "Balanced Triangle",
        "Candy Brutalism": "Balanced Triangle",
    }
    recipe = legacy_recipes.get(recipe, recipe)
    if recipe not in HARMONIES:
        raise ValueError("Unsupported colour recipe")
    data["recipe"] = recipe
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
    triangle = data.get("triangle")
    if triangle is not None:
        if not isinstance(triangle, dict) or set(triangle) != {"colours", "weights", "tone"}:
            raise ValueError("Invalid triangle mix")
        sources, weights, tone = triangle["colours"], triangle["weights"], triangle["tone"]
        if (not isinstance(sources, list) or len(sources) != 3 or
            any(not isinstance(c, str) or not re.fullmatch(r"[0-9a-fA-F]{6}", c) for c in sources) or
            not isinstance(weights, list) or len(weights) != 3 or
            any(isinstance(w, bool) or not isinstance(w, (int, float)) or not math.isfinite(w) or w < 0 for w in weights) or
            sum(weights) <= 0 or isinstance(tone, bool) or not isinstance(tone, (int, float)) or
            not math.isfinite(tone) or not -40 <= tone <= 40):
            raise ValueError("Invalid triangle mix")
    image = data.get("image")
    if image is not None and not isinstance(image, str):
        raise ValueError("Invalid image path")
    return {"image": Path(image) if image else None, "mode": data["mode"],
            "variant": data["variant"], "recipe": recipe,
            "colours": {name: value.lower() for name, value in colours.items()},
            "custom_colours": list(dict.fromkeys(value.lower() for value in custom)),
            "mix_strokes": [(colour.lower(), float(x), float(y)) for colour, x, y in strokes],
            "triangle": triangle}


class PaletteApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=os.environ.get("LINUX_PALETTE_APP_ID", "io.github.LeBao1309.LinuxPalette"))
        self.image = initial_image()
        try:
            self.seeds = image_seeds(self.image) if self.image else [("Dominant", None)]
        except (OSError, ValueError):
            self.image = None
            self.seeds = [("Dominant", None)]
        self.palette = None
        self.dirty = False
        self.pending_change = None
        self.active_role = "primary"
        self.custom_colours = []
        self.mix_strokes = []
        self.candidate_colour = None
        self.role_drafts = {}
        self.undo_history = []
        self.redo_history = []
        self.syncing_studio = False

    def do_activate(self):
        self.window = Gtk.ApplicationWindow(application=self, title="Linux Palette")
        try:
            from caelestia.utils.paths import scheme_path
            self.live_backup = scheme_path.with_name("scheme-live-preview-backup.json")
        except ImportError:
            self.live_backup = None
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
        self.seed_preview = Gtk.Label(xalign=0)
        self.seed_preview.add_css_class("hint")
        sidebar.append(self.seed_preview)
        self.variant = Gtk.DropDown.new_from_strings(VARIANTS)
        self.variant.set_visible(False)
        self.mode = Gtk.DropDown.new_from_strings(("dark", "light"))
        self.mode.set_selected(0)
        self.mode.connect("notify::selected", self.request_refresh)
        self.harmony_index = 1
        self.harmony_picker = Gtk.DropDown.new_from_strings(HARMONIES)
        self.harmony_picker.set_selected(1)
        self.harmony_picker.connect("notify::selected", self.choose_harmony)
        sidebar.append(self.harmony_picker)
        self.recipe_hint = Gtk.Label(xalign=0, wrap=True, css_classes=["hint"])
        sidebar.append(self.recipe_hint)
        sidebar.append(Gtk.Label(label="Dark or light", xalign=0))
        sidebar.append(self.mode)
        sidebar.append(Gtk.Separator())
        sidebar.append(Gtk.Label(label="3 · MAKE IT YOURS", xalign=0, css_classes=["step"]))
        self.edit_mode = Gtk.ToggleButton(label="Open Color Studio…")
        self.edit_mode.connect("toggled", self.toggle_edit)
        sidebar.append(self.edit_mode)
        self.show_all = Gtk.CheckButton(label="Show all colour roles")
        self.show_all.connect("toggled", self.update_role_choices)
        self.show_all.set_visible(False)
        sidebar.append(self.show_all)
        studio_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.studio_actions = studio_actions
        undo = Gtk.Button(label="Undo")
        undo.connect("clicked", self.undo_last_colour)
        studio_actions.append(undo)
        redo = Gtk.Button(label="Redo")
        redo.connect("clicked", self.redo_last_colour)
        studio_actions.append(redo)
        self.regenerate_primary = Gtk.CheckButton(label="Regenerate related colours using current recipe")
        self.regenerate_primary.set_tooltip_text("Only applies when editing primary")
        studio_actions.append(self.regenerate_primary)
        use_colour = Gtk.Button(label="Use colour for selected role", hexpand=True)
        use_colour.add_css_class("apply-button")
        use_colour.connect("clicked", self.use_candidate)
        studio_actions.append(use_colour)
        self.use_colour_button = use_colour
        studio_actions.set_visible(False)
        outer.append(studio_actions)
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.append(actions)
        export = Gtk.Button(label="Export palette JSON…", hexpand=True)
        export.add_css_class("apply-button")
        export.connect("clicked", self.export)
        actions.append(export)
        apply = Gtk.Button(label="Apply")
        apply.connect("clicked", self.apply)
        apply.set_sensitive(importlib.util.find_spec("caelestia") is not None and not os.getenv("FLATPAK_ID"))
        apply.set_tooltip_text("Requires a host Caelestia session" if not apply.get_sensitive() else "Apply to the current Caelestia desktop")
        actions.append(apply)
        desktop = " ".join(os.getenv(key, "") for key in
                           ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION")).lower()
        is_plasma = "plasma" in desktop and shutil.which("plasma-apply-colorscheme") and not os.getenv("FLATPAK_ID")
        self.desktop_adapter = "kde" if is_plasma else "caelestia" if apply.get_sensitive() and "caelestia" in desktop else None
        self.live_preview_available = self.desktop_adapter is not None
        restore_live = Gtk.Button(label="Restore desktop")
        restore_live.connect("clicked", self.restore_live)
        restore_live.set_sensitive(False)
        self.restore_live_button = restore_live
        if ((self.desktop_adapter == "caelestia" and getattr(self, "live_backup", None) and self.live_backup.is_file())
                or (self.desktop_adapter == "kde" and self.kde_preview_state().is_file())):
            restore_live.set_sensitive(True)
        actions.append(restore_live)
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
        self.studio = self.build_color_studio()
        self.studio.set_visible(False)
        main.append(self.studio)
        preview_pair = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        main.append(preview_pair)
        self.preview = Gtk.Picture()
        self.preview.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.preview.set_can_shrink(True)
        self.preview.set_size_request(-1, 210)
        image_frame = Gtk.ScrolledWindow()
        image_frame.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.NEVER)
        image_frame.set_min_content_height(210)
        image_frame.set_max_content_height(210)
        image_frame.set_hexpand(True)
        self.preview.set_hexpand(True)
        image_frame.set_child(self.preview)
        preview_pair.append(image_frame)
        self.image_frame = image_frame
        terminal = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        terminal.set_hexpand(True)
        terminal.set_size_request(240, 210)
        terminal.add_css_class("terminal-preview")
        self.terminal_provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self.terminal_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 2)
        terminal.append(Gtk.Label(label="bao@caelestia:~", xalign=0, css_classes=["terminal-prompt"]))
        terminal.append(Gtk.Label(label="$ palette preview", xalign=0, css_classes=["terminal-command"]))
        terminal.append(Gtk.Label(label="Generating theme colors…", xalign=0, css_classes=["terminal-output"]))
        terminal.append(Gtk.Label(label="● primary  ● secondary  ● tertiary", xalign=0,
                                  css_classes=["terminal-accents"]))
        terminal.append(Gtk.Label(label="Ready.", xalign=0, css_classes=["terminal-output"]))
        preview_pair.append(terminal)
        self.palette_heading = Gtk.Label(label="Palette colours", xalign=0, css_classes=["step"])
        main.append(self.palette_heading)
        self.swatches = Gtk.FlowBox(column_spacing=12, row_spacing=12, selection_mode=Gtk.SelectionMode.NONE)
        self.swatches.set_valign(Gtk.Align.START)
        self.swatches.set_vexpand(False)
        main.append(self.swatches)
        self.refresh()
        self.window.present()
        GLib.timeout_add(250, self.update_layout)

    def build_color_studio(self):
        studio = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        studio.append(Gtk.Label(label="Color Studio · choose a role, preview a colour, then use it", xalign=0,
                                css_classes=["step"]))
        self.role_picker = Gtk.DropDown.new_from_strings(["primary"])
        self.role_picker.connect("notify::selected", self.role_picker_changed)
        studio.append(self.role_picker)
        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        studio.append(body)
        self.studio_body = body
        self.role_rail = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.role_rail.connect("row-selected", self.role_rail_changed)
        role_scroll = Gtk.ScrolledWindow()
        role_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        role_scroll.set_min_content_width(190)
        role_scroll.set_max_content_height(410)
        role_scroll.set_child(self.role_rail)
        body.append(role_scroll)
        self.role_rail_scroll = role_scroll
        editor = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, hexpand=True)
        body.append(editor)
        self.studio_editor = editor
        self.studio_stack = Gtk.Stack()
        self.studio_stack.set_vhomogeneous(False)
        switcher = Gtk.StackSwitcher(stack=self.studio_stack)
        editor.append(switcher)
        editor.append(self.studio_stack)
        pick = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.studio_stack.add_titled(pick, "pick", "Pick")
        self.color_field = Gtk.DrawingArea()
        self.color_field.set_content_height(190)
        self.color_field.set_hexpand(True)
        self.color_field.set_tooltip_text("Horizontal: chroma. Vertical: tone. Click or drag to preview.")
        self.color_field.set_draw_func(self.draw_color_field)
        field_click = Gtk.GestureClick()
        field_click.connect("pressed", self.color_field_pressed)
        self.color_field.add_controller(field_click)
        field_drag = Gtk.GestureDrag()
        field_drag.connect("drag-begin", self.color_field_drag_begin)
        field_drag.connect("drag-update", self.color_field_drag_update)
        self.color_field.add_controller(field_drag)
        pick.append(self.color_field)
        hue_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hue_row.append(Gtk.Label(label="Hue", width_chars=5, xalign=0))
        self.studio_hue = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 359, 1)
        self.studio_hue.set_hexpand(True)
        self.studio_hue.connect("value-changed", self.studio_hue_changed)
        hue_row.append(self.studio_hue)
        pick.append(hue_row)
        mix = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.studio_stack.add_titled(mix, "mix", "Mix")
        self.mix_pickers = [Gtk.Entry() for _ in range(3)]
        source_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        for name, picker in zip("ABC", self.mix_pickers):
            picker.set_text("#ffffff")
            picker.set_width_chars(8)
            picker.set_max_width_chars(9)
            picker.set_tooltip_text(f"Enter colour {name} as a six-digit HEX value")
            picker.connect("changed", self.mix_picker_changed)
            source_row.append(Gtk.Label(label=name))
            source_row.append(picker)
        self.mix_source = Gtk.DropDown.new_from_strings(("Swatches → A", "Swatches → B", "Swatches → C"))
        source_row.append(self.mix_source)
        mix.append(source_row)
        mix.append(Gtk.Label(label="Choose A, B and C; drag inside the triangle to preview their blend.",
                             xalign=0, wrap=True, css_classes=["hint"]))
        self.mix_point = (1/3, 1/3, 1/3)
        self.mix_triangle = Gtk.DrawingArea()
        self.mix_triangle.set_content_height(230)
        self.mix_triangle.set_hexpand(True)
        self.mix_triangle.set_focusable(True)
        self.mix_triangle.set_draw_func(self.draw_mix_triangle)
        click = Gtk.GestureClick(); click.connect("pressed", lambda _g, _n, x, y: self.pick_mix_point(x, y))
        self.mix_triangle.add_controller(click)
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self.mix_drag_begin)
        drag.connect("drag-update", self.mix_drag_update)
        self.mix_triangle.add_controller(drag)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.mix_key_pressed)
        self.mix_triangle.add_controller(keys)
        mix.append(self.mix_triangle)
        self.mix_tone = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -40, 40, 1)
        self.mix_tone.set_value(0)
        mix.append(Gtk.Label(label="Tone · darker ← 0 → lighter", xalign=0))
        mix.append(self.mix_tone)
        self.mix_result_label = Gtk.Label(xalign=0)
        mix.append(self.mix_result_label)
        self.mix_tone.connect("value-changed", self.mix_ratio_changed)
        self.studio_stack.connect("notify::visible-child-name", self.mix_ratio_changed)
        compare = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.original_chip = Gtk.DrawingArea()
        self.candidate_chip = Gtk.DrawingArea()
        for chip in (self.original_chip, self.candidate_chip):
            chip.set_size_request(70, 38)
            compare.append(chip)
        self.studio_hex = Gtk.Entry()
        self.studio_hex.set_width_chars(9)
        self.studio_hex.connect("changed", self.studio_hex_changed)
        compare.append(self.studio_hex)
        self.studio_values = Gtk.Label(xalign=0, hexpand=True)
        compare.append(self.studio_values)
        editor.append(compare)
        self.studio_contrast = Gtk.Label(xalign=0)
        editor.append(self.studio_contrast)
        saved = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        saved.append(Gtk.Label(label="Saved swatches · click to preview", xalign=0, css_classes=["step"]))
        self.studio_saved = Gtk.FlowBox(column_spacing=4, row_spacing=4, selection_mode=Gtk.SelectionMode.NONE)
        saved.append(self.studio_saved)
        save_button = Gtk.Button(label="Save candidate as swatch")
        save_button.connect("clicked", self.save_candidate)
        saved.append(save_button)
        editor.append(saved)
        photo = Gtk.Expander(label="Colours from image and recipe")
        self.studio_suggestions = Gtk.FlowBox(column_spacing=4, row_spacing=4,
            selection_mode=Gtk.SelectionMode.NONE)
        photo.set_child(self.studio_suggestions)
        editor.append(photo)
        self.update_role_choices()
        return studio

    def update_role_choices(self, *_):
        roles = (sorted(self.palette) if self.show_all.get_active() else
                 [name for name in SWATCHES if self.palette is None or name in self.palette])
        if not roles:
            roles = ["primary"]
        self.role_names = roles
        if self.active_role not in roles:
            self.active_role = roles[0]
        if not hasattr(self, "role_picker"):
            return
        self.syncing_studio = True
        self.role_picker.set_model(Gtk.StringList.new(roles))
        self.role_picker.set_selected(roles.index(self.active_role))
        while row := self.role_rail.get_first_child():
            self.role_rail.remove(row)
        for name in roles:
            row = Gtk.ListBoxRow()
            row.set_name(name)
            row_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
            if self.palette and name in self.palette:
                rgba = Gdk.RGBA(); rgba.parse("#" + self.palette[name])
                chip = Gtk.DrawingArea()
                chip.set_size_request(17,17)
                chip.set_draw_func(lambda _a,cr,w,h,c=rgba: (cr.set_source_rgb(c.red,c.green,c.blue),cr.rectangle(0,0,w,h),cr.fill()))
                row_content.append(chip)
            row_content.append(Gtk.Label(label=name, xalign=0))
            row.set_child(row_content)
            self.role_rail.append(row)
            if name == self.active_role:
                self.role_rail.select_row(row)
        self.syncing_studio = False
        self.refresh_studio()

    def role_picker_changed(self, *_):
        if not self.syncing_studio and self.role_picker.get_selected() < len(self.role_names):
            self.select_studio_role(self.role_names[self.role_picker.get_selected()])

    def role_rail_changed(self, _list, row):
        if row is not None and not self.syncing_studio:
            self.select_studio_role(row.get_name())

    def select_studio_role(self, role):
        if self.palette is None or role not in self.palette:
            return
        if self.candidate_colour and self.active_role in self.palette:
            if self.candidate_colour != self.palette[self.active_role]:
                self.role_drafts[self.active_role] = self.candidate_colour
        self.active_role = role
        self.candidate_colour = self.role_drafts.get(role, self.palette[role])
        self.syncing_studio = True
        if role in self.role_names:
            self.role_picker.set_selected(self.role_names.index(role))
            row = self.role_rail.get_first_child()
            while row:
                if row.get_name() == role:
                    self.role_rail.select_row(row)
                    break
                row = row.get_next_sibling()
        self.syncing_studio = False
        self.refresh_studio()

    def refresh_studio(self):
        if not hasattr(self, "studio_hex") or not self.palette or self.active_role not in self.palette:
            return
        if not self.candidate_colour:
            self.candidate_colour = self.palette[self.active_role]
        current = self.palette[self.active_role]
        candidate = self.candidate_colour
        self.syncing_studio = True
        self.studio_hex.remove_css_class("error")
        self.studio_hex.set_text("#" + candidate)
        hct = Hct.from_int(0xff000000 | int(candidate, 16))
        self.studio_hue.set_value(hct.hue)
        self.syncing_studio = False
        self.studio_values.set_text(f"H {hct.hue:.0f} · C {hct.chroma:.0f} · T {hct.tone:.0f}")
        pairs = {"primary": "onPrimary", "onPrimary": "primary", "secondary": "onSecondary",
                 "onSecondary": "secondary", "tertiary": "onTertiary", "onTertiary": "tertiary",
                 "surface": "onSurface", "onSurface": "surface"}
        pair = pairs.get(self.active_role)
        if pair and pair in self.palette:
            ratio = contrast_ratio(candidate, self.palette[pair])
            self.studio_contrast.set_text(f"Contrast with {pair}: {ratio:.1f}:1" +
                                          (" · low for text" if ratio < 4.5 else ""))
        else:
            self.studio_contrast.set_text(f"Current #{current} → Preview #{candidate}")
        for chip, value in ((self.original_chip, current), (self.candidate_chip, candidate)):
            rgba = Gdk.RGBA()
            rgba.parse("#" + value)
            chip.set_tooltip_text(("Current" if chip is self.original_chip else "Candidate") + f" #{value}")
            chip.set_draw_func(lambda _a, cr, w, h, c=rgba: (cr.set_source_rgb(c.red,c.green,c.blue), cr.rectangle(0,0,w,h), cr.fill()))
            chip.queue_draw()
        self.color_field.queue_draw()
        self.use_colour_button.set_sensitive(candidate != current)

    def set_candidate(self, colour):
        if not re.fullmatch(r"[0-9a-fA-F]{6}", colour):
            return
        self.field_selection = None
        self.candidate_colour = colour.lower()
        if self.palette and self.candidate_colour != self.palette[self.active_role]:
            self.role_drafts[self.active_role] = self.candidate_colour
        else:
            self.role_drafts.pop(self.active_role, None)
        self.refresh_studio()

    def studio_hex_changed(self, entry):
        if self.syncing_studio:
            return
        value = entry.get_text().lstrip("#")
        if not re.fullmatch(r"[0-9a-fA-F]{6}", value):
            entry.add_css_class("error")
            self.use_colour_button.set_sensitive(False)
            return
        entry.remove_css_class("error")
        self.set_candidate(value)

    def studio_hue_changed(self, scale):
        if self.syncing_studio or not self.candidate_colour:
            return
        hct = Hct.from_int(0xff000000 | int(self.candidate_colour, 16))
        self.set_candidate(hct_hex(scale.get_value(), hct.chroma, hct.tone))

    def draw_color_field(self, _area, cr, width, height):
        hue = round(self.studio_hue.get_value())
        key = (hue,width,height)
        if key != getattr(self,"field_cells_key",None):
            step = 8
            self.field_cells = []
            for y in range(0,height,step):
                for x in range(0,width,step):
                    colour = hct_hex(hue,(x+step/2)/max(width,1)*120,
                                     100-(y+step/2)/max(height,1)*100)
                    self.field_cells.append((x,y,step,tuple(int(colour[i:i+2],16)/255 for i in (0,2,4))))
            self.field_cells_key = key
        for x,y,step,rgb in self.field_cells:
            cr.set_source_rgb(*rgb)
            cr.rectangle(x,y,step,step)
            cr.fill()
        if self.candidate_colour:
            hct = Hct.from_int(0xff000000 | int(self.candidate_colour,16))
            position = getattr(self, "field_selection", None)
            x = min(width-5, max(5, position[0]*width if position else hct.chroma/120*width))
            y = min(height-5, max(5, position[1]*height if position else (100-hct.tone)/100*height))
            cr.set_source_rgb(0,0,0)
            cr.set_line_width(4)
            cr.arc(x,y,6,0,6.2832)
            cr.stroke()
            cr.set_source_rgb(1,1,1)
            cr.set_line_width(2)
            cr.arc(x,y,6,0,6.2832)
            cr.stroke()

    def color_field_pressed(self, _gesture, _presses, x, y):
        self.color_field_pick(x,y)

    def color_field_drag_begin(self, _gesture, x, y):
        self.field_drag_start = (x,y)
        self.color_field_pick(x,y)

    def color_field_drag_update(self, _gesture, dx, dy):
        x,y = self.field_drag_start
        self.color_field_pick(x+dx,y+dy)

    def color_field_pick(self, x, y):
        width, height = max(1,self.color_field.get_width()), max(1,self.color_field.get_height())
        position = (max(0,min(1,x/width)), max(0,min(1,y/height)))
        chroma = max(0,min(120,x/width*120))
        tone = max(0,min(100,100-y/height*100))
        self.set_candidate(hct_hex(self.studio_hue.get_value(),chroma,tone))
        self.field_selection = position
        self.color_field.queue_draw()

    def mix_ratio_changed(self, *_):
        if self.syncing_studio or not self.palette:
            return
        colours = self.mix_colours()
        if colours is None:
            return
        base = triangle_mix(colours, self.mix_point)
        lab = _oklab(base)
        colour = _from_oklab(max(0, min(1, lab[0] + self.mix_tone.get_value()/100)), lab[1], lab[2]) if self.mix_tone.get_value() else base
        a,b,c = self.mix_point
        self.mix_result_label.set_text(f"A {a:.0%} · B {b:.0%} · C {c:.0%}   Base #{base} → #{colour}")
        self.mix_triangle.queue_draw()
        if self.studio_stack.get_visible_child_name() == "mix":
            self.set_candidate(colour)

    def mix_colours(self):
        values = [picker.get_text().removeprefix("#") for picker in self.mix_pickers]
        return [value.lower() for value in values] if all(re.fullmatch(r"[0-9a-fA-F]{6}", value) for value in values) else None

    def mix_picker_changed(self, *_):
        for picker in self.mix_pickers:
            valid = bool(re.fullmatch(r"#?[0-9a-fA-F]{6}", picker.get_text()))
            picker.remove_css_class("error") if valid else picker.add_css_class("error")
        self.mix_ratio_changed()

    def mix_vertices(self, width, height):
        return ((width/2, 8), (8, height-8), (width-8, height-8))

    def draw_mix_triangle(self, _area, cr, width, height):
        vertices = self.mix_vertices(width, height)
        colours = self.mix_colours()
        if colours is None:
            return
        step = 7
        for y in range(0, height, step):
            for x in range(0, width, step):
                weights = self.mix_weights(x+step/2, y+step/2, width, height)
                if min(weights) < 0:
                    continue
                colour = triangle_mix(colours, weights)
                rgb = [int(colour[i:i+2], 16)/255 for i in (0,2,4)]
                cr.set_source_rgb(*rgb); cr.rectangle(x,y,step,step); cr.fill()
        x = sum(w*v[0] for w,v in zip(self.mix_point, vertices))
        y = sum(w*v[1] for w,v in zip(self.mix_point, vertices))
        cr.set_source_rgb(0,0,0); cr.set_line_width(4); cr.arc(x,y,7,0,2*math.pi); cr.stroke()
        cr.set_source_rgb(1,1,1); cr.set_line_width(2); cr.arc(x,y,7,0,2*math.pi); cr.stroke()

    def mix_weights(self, x, y, width, height):
        a,b,c = self.mix_vertices(width, height)
        denominator = (b[1]-c[1])*(a[0]-c[0]) + (c[0]-b[0])*(a[1]-c[1])
        if not denominator:
            return (1/3,)*3
        wa = ((b[1]-c[1])*(x-c[0]) + (c[0]-b[0])*(y-c[1]))/denominator
        wb = ((c[1]-a[1])*(x-c[0]) + (a[0]-c[0])*(y-c[1]))/denominator
        return (wa, wb, 1-wa-wb)

    def mix_drag_begin(self, _gesture, x, y):
        self.mix_drag_origin = (x,y)
        self.pick_mix_point(x,y)

    def mix_drag_update(self, _gesture, dx, dy):
        x,y = self.mix_drag_origin
        self.pick_mix_point(x+dx,y+dy)

    def pick_mix_point(self, x, y):
        self.mix_triangle.grab_focus()
        weights = self.mix_weights(x,y,self.mix_triangle.get_width(),self.mix_triangle.get_height())
        weights = tuple(max(0,w) for w in weights)
        total = sum(weights)
        self.mix_point = tuple(w/total for w in weights) if total else (1/3,)*3
        self.mix_ratio_changed()

    def mix_key_pressed(self, _controller, keyval, _keycode, _state):
        delta = {Gdk.KEY_Left: (-5,0), Gdk.KEY_Right: (5,0),
                 Gdk.KEY_Up: (0,-5), Gdk.KEY_Down: (0,5)}.get(keyval)
        if delta is None:
            return False
        x = sum(w*v[0] for w,v in zip(self.mix_point, self.mix_vertices(self.mix_triangle.get_width(), self.mix_triangle.get_height())))
        y = sum(w*v[1] for w,v in zip(self.mix_point, self.mix_vertices(self.mix_triangle.get_width(), self.mix_triangle.get_height())))
        self.pick_mix_point(x+delta[0], y+delta[1])
        return True

    def use_candidate(self, *_):
        if not self.palette or not self.candidate_colour or self.studio_hex.has_css_class("error"):
            return
        role = self.active_role
        previous = self.palette[role]
        if previous == self.candidate_colour:
            return
        if role == "primary" and self.regenerate_primary.get_active():
            before = dict(self.palette)
            mode = ("dark", "light")[self.mode.get_selected()]
            clusters = [colour for _, colour in self.seeds if colour is not None]
            self.palette = harmonize({**self.palette, "primary": self.candidate_colour},
                                     HARMONIES[self.harmony_index], mode, clusters)
        else:
            before = dict(self.palette)
            self.palette[role] = self.candidate_colour
        self.undo_history.append((before, dict(self.palette), role))
        self.redo_history.clear()
        self.role_drafts.pop(role,None)
        self.dirty = True
        self.update_sample()
        self.render_swatches()
        self.update_role_choices()
        self.refresh_studio()

    def undo_last_colour(self, *_):
        if self.undo_history and self.palette:
            before, after, role = self.undo_history.pop()
            self.redo_history.append((before, after, role))
            self.palette = before
            self.role_drafts.pop(role,None)
            if role == self.active_role:
                self.candidate_colour = self.palette[role]
            self.dirty = True
            self.update_sample()
            self.render_swatches()
            self.update_role_choices()
            self.refresh_studio()

    def redo_last_colour(self, *_):
        if self.redo_history and self.palette:
            before, after, role = self.redo_history.pop()
            self.undo_history.append((before, after, role))
            self.palette = after
            self.role_drafts.pop(role, None)
            if role == self.active_role:
                self.candidate_colour = self.palette[role]
            self.dirty = True
            self.update_sample()
            self.render_swatches()
            self.update_role_choices()
            self.refresh_studio()

    def save_candidate(self, *_):
        if self.candidate_colour and self.candidate_colour not in self.custom_colours:
            self.custom_colours.append(self.candidate_colour)
            self.dirty = True
            self.render_studio_sources()

    def update_layout(self):
        narrow = self.window.get_width() < 950
        if narrow != getattr(self, "last_narrow", None):
            self.content.set_orientation(Gtk.Orientation.VERTICAL if narrow else Gtk.Orientation.HORIZONTAL)
            self.content.reorder_child_after(self.main if narrow else self.sidebar_panel, None)
            self.image_frame.set_visible(not narrow and not self.edit_mode.get_active())
            self.hint.set_visible(not narrow)
            self.studio_body.set_orientation(Gtk.Orientation.VERTICAL if narrow else Gtk.Orientation.HORIZONTAL)
            self.role_picker.set_visible(narrow)
            self.role_rail_scroll.set_visible(not narrow)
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
        self.seed_preview.set_markup(f'<span foreground="#{self.palette["primary"]}">●</span> Palette seed  #{self.palette["primary"]}')
        self.custom_colours = data["custom_colours"]
        self.candidate_colour = None
        self.role_drafts.clear()
        self.undo_history.clear()
        self.redo_history.clear()
        self.mix_strokes = data["mix_strokes"]
        if data.get("triangle"):
            triangle = data["triangle"]
            self.syncing_studio = True
            for picker, colour in zip(self.mix_pickers, triangle["colours"]):
                picker.set_text("#" + colour)
            total = sum(triangle["weights"])
            self.mix_point = tuple(weight/total for weight in triangle["weights"])
            self.mix_tone.set_value(triangle["tone"])
            self.syncing_studio = False
            self.mix_initialised = True
        for colour, _x, _y in self.mix_strokes:
            if colour not in self.custom_colours and len(self.custom_colours) < 256:
                self.custom_colours.append(colour)
        self.dirty = False
        self.last_selection = (0, self.variant.get_selected(), self.mode.get_selected(), self.harmony_index)
        self.path_label.set_text(self.image.name if self.image else "Choose an image")
        self.path_label.set_tooltip_text(str(self.image) if self.image else "")
        if self.image:
            self.preview.set_file(Gio.File.new_for_path(str(self.image)))
        self.recipe_hint.set_text(RECIPE_HINTS[self.harmony_index])
        self.render_swatches()
        self.update_role_choices()
        self.render_studio_sources()
        self.mix_ratio_changed()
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
        if not self.dirty and not self.role_drafts and not self.studio_hex.has_css_class("error"):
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
            seed = self.seeds[self.seed_picker.get_selected()][1]
            base = palette_for(self.image, variant, mode, seed)
            self.seed_preview.set_markup(f'<span foreground="#{base["primary"]}">●</span> Palette seed  #{base["primary"]}')
            clusters = [seed] if seed is not None else []
            self.palette = harmonize(base, HARMONIES[self.harmony_index], mode, clusters)
            self.dirty = False
            self.candidate_colour = None
            self.role_drafts.clear()
            self.undo_history.clear()
            self.redo_history.clear()
            self.last_selection = (self.seed_picker.get_selected(), self.variant.get_selected(), self.mode.get_selected(), self.harmony_index)
            self.preview.set_file(Gio.File.new_for_path(str(self.image)))
            self.recipe_hint.set_text(RECIPE_HINTS[self.harmony_index])
            self.render_swatches()
            self.update_role_choices()
            self.render_studio_sources()
            if not getattr(self, "mix_initialised", False):
                self.syncing_studio = True
                for picker, value in zip(self.mix_pickers, (self.palette["primary"], self.palette["secondary"], self.palette["tertiary"])):
                    picker.set_text("#" + value)
                self.syncing_studio = False
                self.mix_initialised = True
            self.mix_ratio_changed()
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
        self.terminal_provider.load_from_data((
            f".terminal-preview {{ background: #{surface}; padding: 12px; border-radius: 10px; }}"
            f"label.terminal-prompt {{ font-family: monospace; color: #{primary}; font-weight: bold; }}"
            f"label.terminal-command {{ font-family: monospace; color: #{foreground}; }}"
            f"label.terminal-accents {{ font-family: monospace; color: #{self.palette['tertiary']}; }}"
            f"label.terminal-output {{ font-family: monospace; color: #{self.palette.get('secondary', foreground)}; }}"
        ).encode())
        self.contrast.set_text(f"Text contrast {contrast_ratio(surface, foreground):.1f}:1 · Button contrast {contrast_ratio(primary, on_primary):.1f}:1")
        if getattr(self, "live_preview_available", False):
            source = getattr(self, "live_preview_source", 0)
            if source:
                GLib.source_remove(source)
            self.live_preview_source = GLib.timeout_add(350, self.apply_live_preview)

    def apply_live_preview(self):
        self.live_preview_source = 0
        self.apply_to_desktop(keep_backup=True)
        return GLib.SOURCE_REMOVE

    def render_swatches(self, *_):
        if self.palette is None:
            return
        while child := self.swatches.get_first_child():
            self.swatches.remove(child)
        for name in ("primary", "secondary", "tertiary", "surface", "onSurface"):
            colour = self.palette[name]
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            box.add_css_class("palette-card")
            paint = Gtk.DrawingArea()
            paint.set_size_request(105, 42)
            rgba = Gdk.RGBA(); rgba.parse("#" + colour)
            paint.set_draw_func(lambda _a, cr, w, h, c=rgba: (cr.set_source_rgb(c.red,c.green,c.blue), cr.rectangle(0,0,w,h), cr.fill()))
            box.append(paint)
            box.append(Gtk.Label(label=name))
            self.swatches.insert(box, -1)

    def toggle_edit(self, *_):
        editing = self.edit_mode.get_active()
        self.studio.set_visible(editing)
        self.studio_actions.set_visible(editing)
        self.sample.set_visible(not editing)
        self.contrast.set_visible(not editing)
        self.swatches.set_visible(not editing)
        self.palette_heading.set_visible(not editing)
        self.main_heading.set_visible(not editing)
        self.show_all.set_visible(editing)
        self.image_frame.set_visible(not editing)
        self.edit_mode.set_label("✕" if editing else "Open Color Studio…")
        self.edit_mode.set_tooltip_text("Close Color Studio" if editing else "Open Color Studio")
        self.render_swatches()

    def remove_custom_colour(self, _button, colour):
        self.custom_colours.remove(colour)
        self.dirty = True
        self.render_studio_sources()

    def render_studio_sources(self):
        if not hasattr(self, "studio_saved") or not self.palette:
            return
        for grid in (self.studio_saved, self.studio_suggestions):
            while child := grid.get_first_child():
                grid.remove(child)
        for colour in self.custom_colours:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            row.append(self.studio_swatch(colour, f"Saved #{colour}"))
            remove = Gtk.Button(label="×")
            remove.set_tooltip_text(f"Remove saved #{colour}")
            remove.connect("clicked", self.remove_custom_colour, colour)
            row.append(remove)
            self.studio_saved.insert(row, -1)
        mode = ("dark", "light")[self.mode.get_selected()]
        for label, colour in suggested_colours(self.palette, self.seeds, mode):
            self.studio_suggestions.insert(self.studio_swatch(colour, label), -1)

    def studio_swatch(self, colour, label):
        button = Gtk.Button()
        button.set_tooltip_text(f"{label}: #{colour}")
        paint = Gtk.DrawingArea()
        paint.set_size_request(27,27)
        rgba = Gdk.RGBA(); rgba.parse("#" + colour)
        paint.set_draw_func(lambda _a,cr,w,h,c=rgba: (cr.set_source_rgb(c.red,c.green,c.blue),cr.rectangle(0,0,w,h),cr.fill()))
        button.set_child(paint)
        button.connect("clicked", self.studio_swatch_clicked, colour)
        return button

    def studio_swatch_clicked(self, _button, colour):
        if self.studio_stack.get_visible_child_name() == "mix":
            picker = self.mix_pickers[self.mix_source.get_selected()]
            picker.set_text("#" + colour)
            self.mix_source.set_selected((self.mix_source.get_selected() + 1) % 3)
            self.mix_ratio_changed()
        else:
            self.set_candidate(colour)

    def choose_harmony(self, *_):
        if getattr(self, "restoring", False):
            return
        self.harmony_index = self.harmony_picker.get_selected()
        self.request_refresh()

    def apply(self, *_):
        if getattr(self, "desktop_adapter", None) == "kde":
            self.apply_kde_preview(commit=True)
            return
        self.apply_to_desktop(keep_backup=False)

    def apply_to_desktop(self, keep_backup):
        if getattr(self, "desktop_adapter", None) == "kde":
            self.apply_kde_preview(commit=False)
            return
        if self.palette is None:
            self.status.set_text("Generate a valid preview first.")
            return
        if self.studio_hex.has_css_class("error"):
            self.status.set_text("Fix the invalid Color Studio HEX value before applying.")
            return
        if self.role_drafts:
            self.status.set_text("Use or discard the Color Studio preview before applying.")
            return
        if self.mix_colours() is None:
            self.status.set_text("Enter valid HEX colours for A, B and C before applying.")
            return
        try:
            from caelestia.utils.paths import scheme_path
            from caelestia.utils.scheme import Scheme, get_scheme
            from caelestia.utils.theme import apply_colours
            from caelestia.utils.wallpaper import get_wallpaper, set_wallpaper
            from caelestia.utils.material.generator import gen_scheme
        except ImportError:
            self.status.set_text("Caelestia CLI is needed for Apply. Use Export instead.")
            return
        backup = getattr(self, "live_backup", None) if keep_backup else None
        if keep_backup and backup is None:
            backup = scheme_path.with_name("scheme-live-preview-backup.json")
        elif backup is None:
            backup = scheme_path.with_name("scheme-before-palette-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".json")
        previous_wallpaper = get_wallpaper()
        try:
            if not backup.exists():
                shutil.copy2(scheme_path, backup)
            if keep_backup:
                self.live_backup = backup
            if self.image is not None:
                set_wallpaper(self.image, no_smart=True)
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
            self.status.set_text("Live desktop preview active. Use Restore desktop to revert." if keep_backup else "Scheme applied to Caelestia.")
            self.status.set_tooltip_text(str(backup))
            if keep_backup:
                self.live_backup = backup
                self.restore_live_button.set_sensitive(True)
        except Exception as exc:
            if backup.exists():
                try:
                    if previous_wallpaper:
                        set_wallpaper(Path(previous_wallpaper), no_smart=True)
                    shutil.copy2(backup, scheme_path)
                    restored = get_scheme()
                    apply_colours(restored.colours, restored.mode)
                    if keep_backup:
                        backup.unlink(missing_ok=True)
                        self.live_backup = None
                        self.restore_live_button.set_sensitive(False)
                except Exception as rollback_error:
                    self.status.set_text(f"Apply failed and rollback failed. Backup: {backup}. {rollback_error}")
                    return
            self.status.set_text(f"Apply failed; scheme restored. Other theme files may need recovery: {exc}")

    def restore_live(self, *_):
        if getattr(self, "desktop_adapter", None) == "kde":
            state_path = self.kde_preview_state()
            try:
                state = json.loads(state_path.read_text())
                if not isinstance(state.get("scheme"), str) or not state["scheme"] or len(state["scheme"]) > 200 or any(c in state["scheme"] for c in "\r\n\0"):
                    raise ValueError("Invalid saved Plasma scheme name")
                subprocess.run(["plasma-apply-colorscheme", state["scheme"]], check=True, timeout=8)
                if state.get("preview_file"):
                    preview_file = Path(state["preview_file"])
                    expected_dir = Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local/share")) / "color-schemes"
                    if preview_file.parent == expected_dir and re.fullmatch(r"LinuxPalettePreview-[a-f0-9]{12}\.colors", preview_file.name):
                        preview_file.unlink(missing_ok=True)
                state_path.unlink(missing_ok=True)
                self.restore_live_button.set_sensitive(False)
                self.status.set_text("Previous Plasma color scheme restored.")
            except Exception as exc:
                self.status.set_text(f"Plasma restore failed; backup kept: {exc}")
            return
        backup = getattr(self, "live_backup", None)
        if backup is None or not backup.is_file():
            self.status.set_text("No live preview backup is available.")
            return
        try:
            from caelestia.utils.paths import scheme_path
            from caelestia.utils.scheme import get_scheme
            from caelestia.utils.theme import apply_colours
            shutil.copy2(backup, scheme_path)
            scheme = get_scheme()
            apply_colours(scheme.colours, scheme.mode)
            backup.unlink()
            self.live_backup = None
            self.restore_live_button.set_sensitive(False)
            self.status.set_text("Previous Caelestia theme restored.")
        except Exception as exc:
            self.status.set_text(f"Restore failed; backup kept at {backup}: {exc}")

    def kde_preview_state(self):
        state_home = Path(os.getenv("XDG_STATE_HOME", Path.home() / ".local/state"))
        return state_home / "linux-palette" / "kde-preview.json"

    def apply_kde_preview(self, commit=False):
        if self.palette is None:
            return
        state_path = self.kde_preview_state()
        scheme_id = "LinuxPalettePreview-" + hashlib.sha256(json.dumps(self.palette, sort_keys=True).encode()).hexdigest()[:12]
        scheme_text = kde_scheme(self.palette, scheme_id)
        preview_file = Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local/share")) / f"color-schemes/{scheme_id}.colors"
        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            if not state_path.exists():
                kdeglobals = Path(os.getenv("XDG_CONFIG_HOME", Path.home() / ".config")) / "kdeglobals"
                config = configparser.ConfigParser(interpolation=None)
                config.read(kdeglobals)
                current = config.get("General", "ColorScheme", fallback="")
                if not current:
                    raise ValueError("Cannot detect the current Plasma color scheme")
                temp_state = state_path.with_suffix(".tmp")
                temp_state.write_text(json.dumps({"scheme": current, "preview_file": ""}))
                temp_state.replace(state_path)
                self.restore_live_button.set_sensitive(True)
            preview_file.parent.mkdir(parents=True, exist_ok=True)
            temp_file = preview_file.with_suffix(".tmp")
            temp_file.write_text(scheme_text)
            temp_file.replace(preview_file)
            previous = json.loads(state_path.read_text()).get("preview_file")
            subprocess.run(["plasma-apply-colorscheme", scheme_id], check=True, timeout=8)
            config = configparser.ConfigParser(interpolation=None)
            config.read(Path(os.getenv("XDG_CONFIG_HOME", Path.home() / ".config")) / "kdeglobals")
            if config.get("General", "ColorScheme", fallback="") != scheme_id:
                raise RuntimeError("Plasma did not activate the generated color scheme")
            state = json.loads(state_path.read_text())
            state["preview_file"] = str(preview_file)
            temp_state = state_path.with_suffix(".tmp")
            temp_state.write_text(json.dumps(state))
            temp_state.replace(state_path)
            if previous and previous != str(preview_file):
                old = Path(previous)
                if old.parent == preview_file.parent and re.fullmatch(r"LinuxPalettePreview-[a-f0-9]{12}\.colors", old.name):
                    old.unlink(missing_ok=True)
            if commit:
                state_path.unlink(missing_ok=True)
                self.restore_live_button.set_sensitive(False)
                self.status.set_text("Color scheme applied to Plasma.")
            else:
                self.restore_live_button.set_sensitive(True)
                self.status.set_text("Live Plasma preview active. Use Restore desktop to revert.")
        except Exception as exc:
            self.status.set_text(f"Plasma preview failed: {exc}")

    def do_shutdown(self):
        if getattr(self, "desktop_adapter", None) == "kde" and self.kde_preview_state().is_file():
            self.restore_live()
        backup = getattr(self, "live_backup", None)
        if backup and backup.is_file():
            self.restore_live()
        Gtk.Application.do_shutdown(self)

    def export(self, *_):
        if self.palette is None or self.studio_hex.has_css_class("error"):
            self.status.set_text("Generate a palette and fix HEX values first.")
            return
        if self.role_drafts:
            self.status.set_text("Use or discard the Color Studio preview before exporting.")
            return
        if self.mix_colours() is None:
            self.status.set_text("Enter valid HEX colours for A, B and C before exporting.")
            return
        self.export_snapshot = (self.image, ("dark", "light")[self.mode.get_selected()],
            VARIANTS[self.variant.get_selected()], dict(self.palette), HARMONIES[self.harmony_index],
            list(self.custom_colours), list(self.mix_strokes),
            {"colours": self.mix_colours(), "weights": list(self.mix_point), "tone": self.mix_tone.get_value()})
        dialog = Gtk.FileDialog(title="Export palette", initial_name="palette.json")
        dialog.save(self.window, None, self.export_chosen)

    def export_chosen(self, dialog, result):
        try:
            path = Path(dialog.save_finish(result).get_path())
            export_palette(path, *self.export_snapshot)
            current = (self.image, ("dark", "light")[self.mode.get_selected()],
                VARIANTS[self.variant.get_selected()], self.palette,
                HARMONIES[self.harmony_index], self.custom_colours, self.mix_strokes,
                {"colours": self.mix_colours(), "weights": list(self.mix_point), "tone": self.mix_tone.get_value()})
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
