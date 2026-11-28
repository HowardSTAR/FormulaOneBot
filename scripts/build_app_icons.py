"""Generate PWA installation icons from the supplied helmet artwork."""
from pathlib import Path
from PIL import Image

root = Path(__file__).resolve().parents[1]
public = root / "front" / "public"
with Image.open(root / "art" / "pwa" / "helmet.jpg") as source:
    image = source.convert("RGB")

for size in (180, 192, 512):
    image.resize((size, size), Image.Resampling.LANCZOS).save(
        public / f"pwa-icon-{size}.png", optimize=True
    )

# Leave clearance for Android launchers to crop the decorative outer edges.
maskable = Image.new("RGB", (512, 512), image.getpixel((0, 0)))
maskable.paste(image.resize((448, 448), Image.Resampling.LANCZOS), (32, 32))
maskable.save(public / "pwa-icon-maskable-512.png", optimize=True)
