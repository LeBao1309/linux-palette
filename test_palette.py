import tempfile
import unittest
import json
from pathlib import Path

from PIL import Image

from palette import HARMONIES, VARIANTS, harmonize, image_seeds, palette_for, export_palette, contrast_ratio


class PaletteTest(unittest.TestCase):
    def test_generation_and_harmonies(self):
        with tempfile.TemporaryDirectory() as temp:
            image = Path(temp) / "sample.png"
            Image.new("RGB", (16, 16), "#138ca7").save(image)
            seeds = image_seeds(image)
            self.assertTrue(seeds)
            for variant in VARIANTS:
                palette = palette_for(image, variant, "dark")
                self.assertTrue({"primary", "secondary", "tertiary", "surface", "onSurface"} <= palette.keys())
                for harmony in HARMONIES:
                    result = harmonize(palette, harmony, "dark")
                    self.assertEqual(len(result), len(palette))
                    self.assertEqual(len(result["primary"]), 6)
            output = Path(temp) / "palette.json"
            export_palette(output, image, "dark", "tonalspot", palette)
            data = json.loads(output.read_text())
            self.assertEqual(data["image"], str(image))
            self.assertEqual(data["colours"], palette)

    def test_contrast_ratio(self):
        self.assertAlmostEqual(contrast_ratio("ffffff", "000000"), 21.0)
        self.assertAlmostEqual(contrast_ratio("123456", "123456"), 1.0)


if __name__ == "__main__":
    unittest.main()
