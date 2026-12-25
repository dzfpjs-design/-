"""Read one explicitly calibrated, headerless temperature raster. No image heuristics."""
from typing import Literal

from PIL import Image

ThermalFormat = Literal["u16le-640x512-k004-v1"]
SIZE = (640, 512)
# Counts are 0.04 Kelvin. 80 C is the display break, never a fire classification.
HOT = (8000 + 27315 + 3) // 4


def raster(raw):
    if len(raw) != 2 * SIZE[0] * SIZE[1]:
        raise ValueError("Wrong thermal raster size")
    values = Image.frombytes("I;16", SIZE, raw).convert("I")
    low, high = values.getextrema()
    # This interchange profile accepts 200..1000 K only, no no-data markers.
    if low < 5000 or high > 25000:
        raise ValueError("Unsupported range or uncalibrated thermal data")
    return values


def hot(values):
    return values.point(lambda n: (n - (HOT-1))*255).convert("L")


def reading(raw):
    values = raster(raw)
    return dict(peak_c=(values.getextrema()[1]*4 - 27315)/100,
                pixels_80c=hot(values).histogram()[255])


def render(raw):
    """Preserve relative contrast below the break. Use one warm palette above it."""
    values = raster(raw)
    low, high = values.getextrema()
    floor, ceiling = min(low, HOT-1), min(high, HOT-1)
    span = max(500, ceiling-floor)
    gray = values.point(lambda n: (n-floor)*(178/span)+30).convert("L")
    base = Image.merge("RGB", (gray, gray, gray))
    yellow = values.point(lambda n: (n-HOT)*.05+55).convert("L")
    color = Image.merge("RGB", (Image.new("L", SIZE, 255), yellow, Image.new("L", SIZE, 18)))
    return Image.composite(color, base, hot(values))
