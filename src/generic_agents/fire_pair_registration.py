"""Fixed-lens crosshair estimates. No geolocation or fire decision is produced."""
from datetime import timedelta
from typing import Annotated

from pydantic import Field, model_validator

from .contracts import Contract, digest

Dimension = Annotated[int, Field(strict=True, ge=128, le=4096)]
Size = tuple[Dimension, Dimension]
Coefficient = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=-65536, le=65536)]
Depth = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=1, le=20000)]


class Exposure(Contract):
    profile_sha256: str = Field(pattern='^[a-f0-9]{64}$')
    depth_m: Depth


class Profile(Contract):
    """Visible pixel centre -> infrared pixel centre at the measured target plane."""
    visible_size: Size
    thermal_size: Size
    affine: tuple[Coefficient, Coefficient, Coefficient, Coefficient, Coefficient, Coefficient]
    parallax: tuple[Coefficient, Coefficient]
    near_m: Depth
    far_m: Depth
    max_skew_ms: int = Field(strict=True, ge=0, le=100)

    @model_validator(mode='after')
    def check_geometry(self):
        a, b, _, d, e, _ = self.affine
        det = a*e-b*d
        if (self.near_m > self.far_m or det <= 1e-6 or a*a+b*b+d*d+e*e > 25*det
                or any(w*h > 4194304 for w,h in (self.visible_size, self.thermal_size))):
            raise ValueError('请核对镜头标定和距离范围。')
        for z in (self.near_m, self.far_m):
            A, B, C, D, E, F = self._forward(z)
            if (not 0 < A*.5+B*.5+C < 1 or not 0 < D*.5+E*.5+F < 1
                    or not .01 <= A*E-B*D <= 100):
                raise ValueError('标定画面范围不匹配。')
        return self

    @property
    def pin(self):
        return digest(self.model_dump(mode='json'))

    def _forward(self, depth):
        a, b, c, d, e, f = self.affine
        sx, sy = self.parallax
        w, h = self.visible_size
        u, v = self.thermal_size
        # A CSS pointer spans [0,width]. Calibration uses integer pixel centres.
        return (a*w/u, b*h/u, (c+sx/depth+.5-(a+b)*.5)/u,
                d*w/v, e*h/v, (f+sy/depth+.5-(d+e)*.5)/v)

    def map_pair(self, exposure, sizes, skew):
        z = exposure.depth_m
        if (exposure.profile_sha256 != self.pin or not self.near_m <= z <= self.far_m
                or tuple(sizes) != (self.visible_size, self.thermal_size)
                or abs(skew) > timedelta(milliseconds=self.max_skew_ms)):
            return None
        forward = self._forward(z)
        a, b, c, d, e, f = forward
        det = a*e-b*d
        reverse = (e/det, -b/det, (b*f-e*c)/det, -d/det, a/det, (d*c-a*f)/det)
        return dict(forward=list(forward), reverse=list(reverse))
