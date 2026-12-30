import re
from pathlib import Path

import geonamescache
import requests
from django.conf import settings

from routing.models import LocationCache

NOMINATIM_URL = 'https://nominatim.openstreetmap.org/search'

# Lazy in-memory city lookup for zero-latency US "City, ST" resolution.
_LOCAL_CITY_LOOKUP: dict[tuple[str, str], tuple[float, float, str]] | None = None

US_STATE_NAMES = {
    'alabama': 'AL', 'alaska': 'AK', 'arizona': 'AZ', 'arkansas': 'AR',
    'california': 'CA', 'colorado': 'CO', 'connecticut': 'CT', 'delaware': 'DE',
    'district of columbia': 'DC', 'florida': 'FL', 'georgia': 'GA', 'hawaii': 'HI',
    'idaho': 'ID', 'illinois': 'IL', 'indiana': 'IN', 'iowa': 'IA',
    'kansas': 'KS', 'kentucky': 'KY', 'louisiana': 'LA', 'maine': 'ME',
    'maryland': 'MD', 'massachusetts': 'MA', 'michigan': 'MI', 'minnesota': 'MN',
    'mississippi': 'MS', 'missouri': 'MO', 'montana': 'MT', 'nebraska': 'NE',
    'nevada': 'NV', 'new hampshire': 'NH', 'new jersey': 'NJ', 'new mexico': 'NM',
    'new york': 'NY', 'north carolina': 'NC', 'north dakota': 'ND', 'ohio': 'OH',
    'oklahoma': 'OK', 'oregon': 'OR', 'pennsylvania': 'PA', 'rhode island': 'RI',
    'south carolina': 'SC', 'south dakota': 'SD', 'tennessee': 'TN', 'texas': 'TX',
    'utah': 'UT', 'vermont': 'VT', 'virginia': 'VA', 'washington': 'WA',
    'west virginia': 'WV', 'wisconsin': 'WI', 'wyoming': 'WY',
}


def _get_local_city_lookup() -> dict[tuple[str, str], tuple[float, float, str]]:
    global _LOCAL_CITY_LOOKUP
    if _LOCAL_CITY_LOOKUP is not None:
        return _LOCAL_CITY_LOOKUP

    lookup: dict[tuple[str, str], tuple[float, float, str]] = {}
    gc = geonamescache.GeonamesCache()
    for city in gc.get_cities().values():
        if city['countrycode'] == 'US':
            state = city['admin1code'].strip().upper()
            name = city['name'].strip()
            lookup.setdefault(
                (name.lower(), state),
                (float(city['latitude']), float(city['longitude']), f'{name}, {state}, USA'),
            )

    geonames_file = Path(settings.BASE_DIR) / 'data' / 'geonames_us.txt'
    if geonames_file.exists():
        for line in geonames_file.read_text(encoding='utf-8').splitlines():
            parts = line.split('\t')
            if len(parts) >= 11 and parts[4]:
                name = parts[2].strip()
                state = parts[4].strip().upper()
                lookup.setdefault(
                    (name.lower(), state),
                    (float(parts[9]), float(parts[10]), f'{name}, {state}, USA'),
                )

    _LOCAL_CITY_LOOKUP = lookup
    return lookup


def _parse_lat_lon(query: str) -> tuple[float, float] | None:
    match = re.match(r'^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$', query)
    if not match:
        return None
    lat, lon = float(match.group(1)), float(match.group(2))
    if -90 <= lat <= 90 and -180 <= lon <= 180:
        return (lat, lon)
    return None


def geocode_us_location(query: str) -> tuple[float, float, str, int]:
    """
    Resolve a US location string to (latitude, longitude, display_name, external_api_calls).
    Checks lat/lon literals, DB LocationCache, and local US city dataset before Nominatim.
    """
    cleaned = query.strip()
    if not cleaned:
        raise ValueError('Location query cannot be empty.')

    # 1. Direct "lat, lon" input.
    coords = _parse_lat_lon(cleaned)
    if coords:
        return (coords[0], coords[1], cleaned, 0)

    # 2. Cached lookup in SQLite.
    normalized_key = re.sub(r'\s+', ' ', cleaned.lower())
    cached = LocationCache.objects.filter(query=normalized_key).first()
    if cached:
        return (cached.latitude, cached.longitude, cached.display_name, 0)

    # 3. Local "City, State" lookup (0 external API calls).
    parts = [p.strip() for p in cleaned.split(',')]
    if len(parts) >= 2:
        city_part = parts[0].lower()
        state_raw = parts[1].strip().lower()
        state_code = state_raw.upper() if len(state_raw) == 2 else US_STATE_NAMES.get(state_raw, '')
        if state_code:
            hit = _get_local_city_lookup().get((city_part, state_code))
            if hit:
                return (hit[0], hit[1], hit[2], 0)

    # 4. Fallback to Nominatim (restricted to USA) and cache result.
    resp = requests.get(
        NOMINATIM_URL,
        params={'q': cleaned, 'countrycodes': 'us', 'format': 'json', 'limit': 1},
        headers={'User-Agent': 'FuelRouteOptimizer/1.0'},
        timeout=10,
    )
    resp.raise_for_status()
    results = resp.json()
    if not results:
        raise ValueError(f'Could not find US location: "{query}".')

    lat = float(results[0]['lat'])
    lon = float(results[0]['lon'])
    display_name = results[0].get('display_name', cleaned)[:255]

    LocationCache.objects.update_or_create(
        query=normalized_key,
        defaults={
            'latitude': lat,
            'longitude': lon,
            'display_name': display_name,
        },
    )
    return (lat, lon, display_name, 1)
