import math
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from routing.models import FuelStation

EARTH_RADIUS_MILES = 3958.8
MAX_RANGE_MILES = 500.0
VEHICLE_MPG = 10.0
MAX_TANK_GALLONS = MAX_RANGE_MILES / VEHICLE_MPG  # 50.0 gallons


@dataclass
class StationRecord:
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    retail_price: float
    latitude: float
    longitude: float


class StationSpatialIndex:
    """In-memory 3D ECEF cKDTree over all FuelStation rows for sub-10ms corridor queries."""

    def __init__(self) -> None:
        self.stations: list[StationRecord] = []
        self.xyz: np.ndarray | None = None
        self.tree: cKDTree | None = None

    def ensure_loaded(self) -> None:
        if self.tree is not None:
            return
        qs = FuelStation.objects.all().values(
            'opis_id', 'name', 'address', 'city', 'state',
            'retail_price', 'latitude', 'longitude',
        )
        self.stations = [StationRecord(**row) for row in qs]
        if not self.stations:
            raise ValueError('No fuel stations loaded in database. Run: python manage.py load_fuel_prices')

        lats = np.array([s.latitude for s in self.stations], dtype=np.float64)
        lons = np.array([s.longitude for s in self.stations], dtype=np.float64)
        self.xyz = _latlon_to_xyz(lats, lons)
        self.tree = cKDTree(self.xyz)

    def invalidate(self) -> None:
        self.tree = None
        self.xyz = None
        self.stations = []


_STATION_INDEX = StationSpatialIndex()


def invalidate_station_index() -> None:
    _STATION_INDEX.invalidate()


def _latlon_to_xyz(lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
    lat_r = np.radians(lats)
    lon_r = np.radians(lons)
    cos_lat = np.cos(lat_r)
    x = EARTH_RADIUS_MILES * cos_lat * np.cos(lon_r)
    y = EARTH_RADIUS_MILES * cos_lat * np.sin(lon_r)
    z = EARTH_RADIUS_MILES * np.sin(lat_r)
    return np.column_stack((x, y, z))


def _cumulative_route_miles(coords: list[list[float]]) -> tuple[np.ndarray, np.ndarray]:
    """
    Given GeoJSON [[lon, lat], ...], return (route_xyz, cumulative_miles).
    """
    arr = np.asarray(coords, dtype=np.float64)
    lons = arr[:, 0]
    lats = arr[:, 1]
    xyz = _latlon_to_xyz(lats, lons)

    lat_r = np.radians(lats)
    lon_r = np.radians(lons)
    dlat = np.diff(lat_r)
    dlon = np.diff(lon_r)
    a = np.sin(dlat / 2.0) ** 2 + np.cos(lat_r[:-1]) * np.cos(lat_r[1:]) * np.sin(dlon / 2.0) ** 2
    seg_miles = 2.0 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))

    cum_miles = np.empty(len(coords), dtype=np.float64)
    cum_miles[0] = 0.0
    cum_miles[1:] = np.cumsum(seg_miles)
    return xyz, cum_miles


def _find_corridor_candidates(
    route_xyz: np.ndarray,
    cum_miles: np.ndarray,
    corridor_miles: float,
) -> list[tuple[float, float, StationRecord]]:
    """
    Find all stations within `corridor_miles` of the route, returning
    [(milepost, detour_miles, StationRecord), ...] sorted by milepost.
    """
    _STATION_INDEX.ensure_loaded()
    assert _STATION_INDEX.tree is not None and _STATION_INDEX.xyz is not None

    # Subsample route points roughly every ~2 miles for fast ball query, always keeping endpoints.
    step = max(1, len(route_xyz) // max(1, int(cum_miles[-1] / 2.0)))
    sample_idx = np.unique(np.append(np.arange(0, len(route_xyz), step), len(route_xyz) - 1))
    neighbor_lists = _STATION_INDEX.tree.query_ball_point(route_xyz[sample_idx], r=corridor_miles)

    candidate_ids: set[int] = set()
    for lst in neighbor_lists:
        candidate_ids.update(lst)

    if not candidate_ids:
        return []

    cand_indices = np.fromiter(candidate_ids, dtype=np.int64)
    route_tree = cKDTree(route_xyz)
    dists, nearest_route_idx = route_tree.query(_STATION_INDEX.xyz[cand_indices])

    candidates: list[tuple[float, float, StationRecord]] = []
    for st_idx, detour, r_idx in zip(cand_indices, dists, nearest_route_idx):
        if detour <= corridor_miles:
            candidates.append((float(cum_miles[r_idx]), float(detour), _STATION_INDEX.stations[int(st_idx)]))

    candidates.sort(key=lambda item: (item[0], item[2].retail_price, item[1]))
    return candidates


def _solve_min_cost_stops(
    candidates: list[tuple[float, float, StationRecord]],
    total_miles: float,
) -> list[dict] | None:
    """
    Solve the 500-mile range minimum-cost fueling problem.
    Returns ordered list of fuel stop dicts, or None if a >500 mile gap exists.
    """
    if total_miles <= 0:
        return []

    if not candidates:
        return None

    # Pick the cheapest station near the start (within first 50 miles; fallback to <= 500 miles).
    start_pool = [idx for idx, c in enumerate(candidates) if c[0] <= min(50.0, total_miles)]
    if not start_pool:
        start_pool = [idx for idx, c in enumerate(candidates) if c[0] <= MAX_RANGE_MILES]
    if not start_pool:
        return None

    start_idx = min(start_pool, key=lambda idx: (candidates[idx][2].retail_price, candidates[idx][0]))
    initial_gallons = candidates[start_idx][0] / VEHICLE_MPG

    stops: list[dict] = []
    i = start_idx
    fuel_in_tank = 0.0
    n = len(candidates)

    while True:
        m_i, detour_i, st_i = candidates[i]
        extra_start_gal = initial_gallons if i == start_idx else 0.0

        # Find all stations ahead within 500 miles.
        reachable = []
        j = i + 1
        while j < n and candidates[j][0] - m_i <= MAX_RANGE_MILES:
            if candidates[j][0] > m_i:
                reachable.append(j)
            j += 1

        # Look for the first strictly cheaper station within 500 miles.
        cheaper_j = next((idx for idx in reachable if candidates[idx][2].retail_price < st_i.retail_price), None)

        if cheaper_j is not None:
            dist_to_j = candidates[cheaper_j][0] - m_i
            gal_needed = dist_to_j / VEHICLE_MPG
            buy_gal = max(0.0, gal_needed - fuel_in_tank) + extra_start_gal
            if buy_gal > 1e-4:
                stops.append(_format_stop(len(stops) + 1, st_i, m_i, detour_i, buy_gal))
            fuel_in_tank = max(0.0, fuel_in_tank - gal_needed)
            i = cheaper_j
            continue

        # No cheaper station within 500 miles: can we reach the finish directly?
        remaining_miles = total_miles - m_i
        if remaining_miles <= MAX_RANGE_MILES:
            gal_needed = remaining_miles / VEHICLE_MPG
            buy_gal = max(0.0, gal_needed - fuel_in_tank) + extra_start_gal
            if buy_gal > 1e-4:
                stops.append(_format_stop(len(stops) + 1, st_i, m_i, detour_i, buy_gal))
            break

        # Must refuel to full (50 gal) and drive to the cheapest reachable station ahead.
        if not reachable:
            return None

        best_next = min(
            reachable,
            key=lambda idx: (candidates[idx][2].retail_price, -candidates[idx][0]),
        )
        buy_gal = max(0.0, MAX_TANK_GALLONS - fuel_in_tank) + extra_start_gal
        if buy_gal > 1e-4:
            stops.append(_format_stop(len(stops) + 1, st_i, m_i, detour_i, buy_gal))
        dist_to_next = candidates[best_next][0] - m_i
        fuel_in_tank = MAX_TANK_GALLONS - (dist_to_next / VEHICLE_MPG)
        i = best_next

    return stops


def _format_stop(
    stop_number: int,
    station: StationRecord,
    milepost: float,
    detour_miles: float,
    gallons: float,
) -> dict:
    cost = gallons * station.retail_price
    return {
        'stop_number': stop_number,
        'opis_id': station.opis_id,
        'name': station.name,
        'address': station.address,
        'city': station.city,
        'state': station.state,
        'retail_price': round(station.retail_price, 4),
        'latitude': station.latitude,
        'longitude': station.longitude,
        'milepost': round(milepost, 2),
        'detour_miles': round(detour_miles, 2),
        'gallons_purchased': round(gallons, 3),
        'cost': round(cost, 2),
    }


def optimize_fuel_stops(coords: list[list[float]], total_distance_miles: float) -> dict:
    """
    Compute optimal fuel stops along an OSRM route for a 500-mile range, 10 MPG vehicle.
    Automatically widens the corridor if a sparse stretch has no stations within 15 miles.
    """
    route_xyz, cum_miles = _cumulative_route_miles(coords)
    # Use OSRM's authoritative total distance when scaling mileposts slightly.
    scale = (total_distance_miles / cum_miles[-1]) if cum_miles[-1] > 0 else 1.0
    cum_miles = cum_miles * scale

    stops: list[dict] | None = None
    used_corridor = 15.0
    for corridor in (15.0, 30.0, 60.0, 120.0):
        candidates = _find_corridor_candidates(route_xyz, cum_miles, corridor_miles=corridor)
        stops = _solve_min_cost_stops(candidates, total_distance_miles)
        if stops is not None:
            used_corridor = corridor
            break

    if stops is None:
        raise ValueError('Unable to find a valid fueling plan within 500-mile range along this route.')

    total_gallons = round(total_distance_miles / VEHICLE_MPG, 3)
    total_cost = round(sum(s['gallons_purchased'] * s['retail_price'] for s in stops), 2)

    return {
        'fuel_stops': stops,
        'total_gallons': total_gallons,
        'total_fuel_cost': total_cost,
        'corridor_miles': used_corridor,
    }
