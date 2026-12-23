import tempfile
import unittest
import json
import math
from itertools import combinations
from pathlib import Path

from PIL import Image

from palette import HARMONIES, VARIANTS, harmonize, image_seeds, palette_for, export_palette, load_palette, contrast_ratio, suggested_colours, mixed_colour, blend_hex, triangle_mix, kde_scheme, _oklab


class PaletteTest(unittest.TestCase):
    def test_nine_styles_have_distinct_outputs(self):
        roles = ("primary", "secondary", "tertiary", "surface")
        with tempfile.TemporaryDirectory() as temp:
            image = Path(temp) / "sample.png"
            for seed in ("#138ca7", "#b34444", "#d9bd48", "#777777"):
                Image.new("RGB", (16, 16), seed).save(image)
                for mode in ("light", "dark"):
                    base = palette_for(image, "tonalspot", mode)
                    palettes = {name: harmonize(base, name, mode) for name in HARMONIES}
                    for first, second in combinations(HARMONIES, 2):
                        distance = sum(math.dist(_oklab(palettes[first][role]),
                                                 _oklab(palettes[second][role]))
                                       for role in roles) / len(roles)
                        self.assertGreater(distance, .075, (seed, mode, first, second))

    def test_kde_scheme_uses_palette_roles(self):
        scheme = kde_scheme({"surface": "112233", "onSurface": "ffffff", "primary": "abcdef",
                             "secondary": "123456", "onPrimary": "000000", "surfaceContainer": "445566",
                             "surfaceContainerHigh": "778899"}, "LinuxPalettePreview-test")
        self.assertIn("[Colors:Window]\nBackgroundNormal=17,34,51", scheme)
        self.assertIn("[Colors:Selection]\nBackgroundNormal=171,205,239\nForegroundNormal=0,0,0", scheme)

    def test_generation_and_harmonies(self):
        with tempfile.TemporaryDirectory() as temp:
            image = Path(temp) / "sample.png"
            Image.new("RGB", (16, 16), "#138ca7").save(image)
            seeds = image_seeds(image)
            self.assertTrue(seeds)
            self.assertEqual(len(HARMONIES), 9)
            for mode in ("dark", "light"):
                signatures = set()
                for variant in VARIANTS:
                    palette = palette_for(image, variant, mode)
                    self.assertTrue({"primary", "secondary", "tertiary", "surface", "onSurface"} <= palette.keys())
                    for harmony in HARMONIES:
                        result = harmonize(palette, harmony, mode)
                        self.assertEqual(len(result), len(palette))
                        self.assertEqual(len(result["primary"]), 6)
                        self.assertGreaterEqual(contrast_ratio(result["surface"], result["onSurface"]), 4.5)
                        for role in ("primary", "secondary", "tertiary"):
                            self.assertGreaterEqual(contrast_ratio(result[role], result["on" + role.title()]), 4.5)
                        if variant == "tonalspot":
                            signatures.add(tuple(result[role] for role in ("primary", "secondary", "tertiary", "surface")))
                self.assertEqual(len(signatures), 9)
            output = Path(temp) / "palette.json"
            export_palette(output, image, "dark", "tonalspot", palette, "Signal Point", ["a147ef", "35b98f"],
                           [("ff0000", 50.0, 60.0), ("0000ff", 55.0, 60.0)])
            data = json.loads(output.read_text())
            self.assertEqual(data["image"], str(image))
            self.assertEqual(data["colours"], palette)
            self.assertEqual(data["recipe"], "Signal Point")
            self.assertEqual(data["custom_colours"], ["a147ef", "35b98f"])
            restored = load_palette(output)
            legacy = json.loads(output.read_text())
            legacy["recipe"] = "Điểm Tín Hiệu"
            output.write_text(json.dumps(legacy))
            self.assertEqual(load_palette(output)["recipe"], "Signal Point")
            output.write_text(json.dumps(data))
            self.assertEqual(restored["image"], image)
            self.assertEqual(restored["colours"], palette)
            self.assertEqual(restored["custom_colours"], ["a147ef", "35b98f"])
            self.assertEqual(restored["mix_strokes"], [("ff0000", 50.0, 60.0), ("0000ff", 55.0, 60.0)])
            triangle = {"colours": ["ff0000", "00ff00", "0000ff"],
                        "weights": [0.2, 0.3, 0.5], "tone": 12}
            export_palette(output, image, "dark", "tonalspot", palette, "Signal Point", [], [], triangle)
            self.assertEqual(load_palette(output)["triangle"], triangle)
            data = json.loads(output.read_text())
            data["triangle"]["weights"] = [-1, 1, 1]
            output.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                load_palette(output)
            data["triangle"] = None
            data["colours"]["primary"] = "not-a-colour"
            output.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                load_palette(output)
            data["colours"]["primary"] = "abcdef"
            data["mix_strokes"] = [["ffffff", -1, 20]]
            output.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                load_palette(output)
            choices = suggested_colours(harmonize(palette, "Signal Point", "dark"), seeds, "dark")
            self.assertGreaterEqual(len(choices), 12)
            self.assertEqual(len({value for _, value in choices}), len(choices))

    def test_contrast_ratio(self):
        self.assertAlmostEqual(contrast_ratio("ffffff", "000000"), 21.0)
        self.assertAlmostEqual(contrast_ratio("123456", "123456"), 1.0)

    def test_mixing_board(self):
        self.assertIsNone(mixed_colour([], 50, 50))
        self.assertEqual(mixed_colour([("ff0000", 50, 50)], 50, 50), "ff0000")
        blend = mixed_colour([("ff0000", 50, 50), ("0000ff", 50, 50)], 50, 50)
        self.assertNotIn(blend, ("ff0000", "0000ff"))
        self.assertEqual(blend_hex("ff0000", "0000ff", 0), "ff0000")
        self.assertEqual(blend_hex("ff0000", "0000ff", 1), "0000ff")
        self.assertEqual(blend_hex("ff0000", "0000ff", .25), blend_hex("0000ff", "ff0000", .75))
        self.assertNotIn(blend_hex("ff0000", "0000ff", .5), ("ff0000", "0000ff"))
        sources = ("ff0000", "00ff00", "0000ff")
        for index, source in enumerate(sources):
            self.assertEqual(triangle_mix(sources, tuple(int(i == index) for i in range(3))), source)
        self.assertEqual(triangle_mix(sources, (1, 1, 0)), triangle_mix((sources[1], sources[0], sources[2]), (1, 1, 0)))


if __name__ == "__main__":
    unittest.main()
