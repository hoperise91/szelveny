import numpy as np

from szelveny.gradient import (
    STEP_M,
    bridge_heights,
    gradient_class,
    gradient_pct,
    smooth,
    stretches,
    tile_name,
)


def km_axis(length_m: float) -> np.ndarray:
    return np.arange(0.0, length_m + 1, STEP_M) / 1000


def test_classes():
    assert [gradient_class(v) for v in (0, 2.9, 3, -4.9, 6, 9.9, 10, -14)] == [0, 0, 1, 1, 2, 3, 4, 4]


def test_tile_name():
    assert tile_name(45, 25) == "Copernicus_DSM_COG_10_N45_00_E025_00_DEM.tif"


def test_steady_climb_is_one_stretch():
    km = km_axis(2000)
    h = 100 + km * 1000 * 0.06  # 6 % uphill in the km direction
    (f, t, c, mean), = stretches(km, gradient_pct(km, smooth(h)))
    assert c == 2 and 5.8 < mean < 6.2 and f == 0 and t == km[-1]


def test_down_then_flat():
    km = km_axis(2000)
    h = np.where(km < 1, 500 - km * 1000 * 0.08, 420)  # 8 % downhill, then level
    out = stretches(km, gradient_pct(km, smooth(h)))
    assert out[0][2] == 3 and out[0][3] < 0
    assert out[-1][2] == 0
    assert all(t - f >= 0.05 for f, t, *_ in out)


def test_bridge_flattens_valley():
    km = km_axis(1000)
    h = np.full(len(km), 200.0)
    h[(km > 0.4) & (km < 0.6)] = 150.0  # the DEM sees the valley under the viaduct
    fixed = bridge_heights(km, h, [(0.4, 0.6)])
    assert np.allclose(fixed, 200.0)


def test_short_wobble_absorbed():
    km = km_axis(1000)
    g = np.full(len(km), 1.0)
    g[30:32] = 6.0  # 30 m of noise inside a level stretch
    assert len(stretches(km, g)) == 1
