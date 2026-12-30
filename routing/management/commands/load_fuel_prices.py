import csv
import io
import re
import time
import zipfile
from pathlib import Path

import geonamescache
import requests
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from routing.models import FuelStation, LocationCache

GEONAMES_US_ZIP_URL = 'https://download.geonames.org/export/zip/US.zip'
NOMINATIM_URL = 'https://nominatim.openstreetmap.org/search'

# Approximate geographic centroids for US states/territories as last-resort fallback.
STATE_CENTROIDS = {
    'AL': (32.806671, -86.791130), 'AK': (61.370716, -152.404419),
    'AZ': (33.729759, -111.431221), 'AR': (34.969704, -92.373123),
    'CA': (36.116203, -119.681564), 'CO': (39.059811, -105.311104),
    'CT': (41.597782, -72.755371), 'DE': (39.318523, -75.507141),
    'DC': (38.897438, -77.026817), 'FL': (27.766279, -81.686783),
    'GA': (33.040619, -83.643074), 'HI': (21.094318, -157.498337),
    'ID': (44.240459, -114.478828), 'IL': (40.349457, -88.986137),
    'IN': (39.849426, -86.258278), 'IA': (42.011539, -93.210526),
    'KS': (38.526600, -96.726486), 'KY': (37.668140, -84.670067),
    'LA': (31.169546, -91.867805), 'ME': (44.693947, -69.381927),
    'MD': (39.063946, -76.802101), 'MA': (42.230171, -71.530106),
    'MI': (43.326618, -84.536095), 'MN': (45.694454, -93.900192),
    'MS': (32.741646, -89.678696), 'MO': (38.456085, -92.288368),
    'MT': (46.921925, -110.454353), 'NE': (41.125370, -98.268082),
    'NV': (38.313515, -117.055374), 'NH': (43.452492, -71.563896),
    'NJ': (40.298904, -74.521011), 'NM': (34.840515, -106.248482),
    'NY': (42.165726, -74.948051), 'NC': (35.630066, -79.806419),
    'ND': (47.528912, -99.784012), 'OH': (40.388783, -82.764915),
    'OK': (35.565342, -96.928917), 'OR': (44.572021, -122.070938),
    'PA': (40.590752, -77.209755), 'RI': (41.680893, -71.511780),
    'SC': (33.856892, -80.945007), 'SD': (44.299782, -99.438828),
    'TN': (35.747845, -86.692345), 'TX': (31.054487, -97.563461),
    'UT': (40.150032, -111.862434), 'VT': (44.045876, -72.710686),
    'VA': (37.769337, -78.169968), 'WA': (47.400902, -121.490494),
    'WV': (38.491226, -80.954453), 'WI': (44.268543, -89.616508),
    'WY': (42.755966, -107.302490),
}


def _normalize_city(name: str) -> str:
    """Normalize common US city abbreviations for matching."""
    s = re.sub(r'[.\']', '', name.strip().lower())
    s = re.sub(r'\s+', ' ', s)
    replacements = [
        (r'\bst\b', 'saint'),
        (r'\bste\b', 'sainte'),
        (r'\bft\b', 'fort'),
        (r'\bmt\b', 'mount'),
        (r'\bn\b', 'north'),
        (r'\bs\b', 'south'),
        (r'\be\b', 'east'),
        (r'\bw\b', 'west'),
    ]
    for pattern, repl in replacements:
        s = re.sub(pattern, repl, s)
    return s


def _build_city_lookup(stdout) -> dict[tuple[str, str], tuple[float, float]]:
    """Build a (normalized_city, state) -> (lat, lon) lookup from GeoNames US.zip and geonamescache."""
    lookup: dict[tuple[str, str], tuple[float, float]] = {}

    # 1. Seed with geonamescache (offline).
    gc = geonamescache.GeonamesCache()
    for city in gc.get_cities().values():
        if city['countrycode'] == 'US':
            state = city['admin1code'].strip().upper()
            raw_key = (city['name'].strip().lower(), state)
            norm_key = (_normalize_city(city['name']), state)
            coords = (float(city['latitude']), float(city['longitude']))
            lookup.setdefault(raw_key, coords)
            lookup.setdefault(norm_key, coords)

    # 2. Enrich with GeoNames US postal/place dataset (~29.5k US towns).
    cache_path = Path(settings.BASE_DIR) / 'data' / 'geonames_us.txt'
    lines: list[str] = []
    if cache_path.exists():
        lines = cache_path.read_text(encoding='utf-8').splitlines()
    else:
        stdout.write('Downloading GeoNames US postal dataset for fast offline geocoding...')
        resp = requests.get(GEONAMES_US_ZIP_URL, timeout=30)
        resp.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            text = zf.read('US.txt').decode('utf-8')
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(text, encoding='utf-8')
        lines = text.splitlines()

    for line in lines:
        parts = line.split('\t')
        if len(parts) >= 11 and parts[4]:
            city_raw = parts[2].strip()
            state = parts[4].strip().upper()
            coords = (float(parts[9]), float(parts[10]))
            lookup.setdefault((city_raw.lower(), state), coords)
            lookup.setdefault((_normalize_city(city_raw), state), coords)

    return lookup


def _geocode_nominatim(city: str, state: str) -> tuple[float, float] | None:
    """Fallback single-query geocoder via Nominatim, cached in LocationCache."""
    query = f'{city}, {state}, USA'
    cached = LocationCache.objects.filter(query__iexact=query).first()
    if cached:
        return (cached.latitude, cached.longitude)

    try:
        resp = requests.get(
            NOMINATIM_URL,
            params={'q': query, 'countrycodes': 'us', 'format': 'json', 'limit': 1},
            headers={'User-Agent': 'FuelRouteOptimizer/1.0'},
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        if data:
            lat = float(data[0]['lat'])
            lon = float(data[0]['lon'])
            LocationCache.objects.update_or_create(
                query=query.lower(),
                defaults={
                    'latitude': lat,
                    'longitude': lon,
                    'display_name': data[0].get('display_name', query)[:255],
                },
            )
            return (lat, lon)
    except Exception:
        return None
    return None


class Command(BaseCommand):
    help = 'Load and geocode fuel prices from the assessment CSV into FuelStation.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--csv',
            default=str(Path(settings.BASE_DIR) / 'fuel-prices-for-be-assessment.csv'),
            help='Path to fuel prices CSV file.',
        )
        parser.add_argument(
            '--skip-nominatim',
            action='store_true',
            help='Skip Nominatim HTTP calls for unmatched small towns and use state centroid fallback.',
        )

    def handle(self, *args, **options):
        csv_path = Path(options['csv'])
        if not csv_path.exists():
            self.stderr.write(self.style.ERROR(f'CSV file not found: {csv_path}'))
            return

        lookup = _build_city_lookup(self.stdout)

        # Deduplicate by OPIS Truckstop ID, keeping the lowest retail price.
        stations_by_id: dict[int, dict] = {}
        with csv_path.open('r', encoding='utf-8', newline='') as f:
            reader = csv.DictReader(f)
            for row in reader:
                opis_id = int(row['OPIS Truckstop ID'].strip())
                price = float(row['Retail Price'].strip())
                existing = stations_by_id.get(opis_id)
                if existing is None or price < existing['retail_price']:
                    stations_by_id[opis_id] = {
                        'opis_id': opis_id,
                        'name': row['Truckstop Name'].strip(),
                        'address': row['Address'].strip(),
                        'city': row['City'].strip(),
                        'state': row['State'].strip().upper(),
                        'rack_id': int(row['Rack ID'].strip()),
                        'retail_price': price,
                    }

        self.stdout.write(f'Deduplicated {len(stations_by_id)} unique OPIS truckstops.')

        nominatim_calls = 0
        centroid_fallbacks = 0
        station_objects: list[FuelStation] = []

        for data in stations_by_id.values():
            city = data['city']
            state = data['state']
            coords = (
                lookup.get((city.lower(), state))
                or lookup.get((_normalize_city(city), state))
            )

            if coords is None and not options['skip_nominatim']:
                coords = _geocode_nominatim(city, state)
                if coords is not None:
                    lookup[(city.lower(), state)] = coords
                nominatim_calls += 1
                time.sleep(1.0)  # Respect Nominatim 1 req/sec policy

            if coords is None:
                coords = STATE_CENTROIDS.get(state)
                centroid_fallbacks += 1

            if coords is None:
                continue

            station_objects.append(
                FuelStation(
                    opis_id=data['opis_id'],
                    name=data['name'],
                    address=data['address'],
                    city=city,
                    state=state,
                    rack_id=data['rack_id'],
                    retail_price=data['retail_price'],
                    latitude=coords[0],
                    longitude=coords[1],
                )
            )

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(station_objects, batch_size=1000)

        self.stdout.write(
            self.style.SUCCESS(
                f'Loaded {len(station_objects)} stations '
                f'(Nominatim lookups: {nominatim_calls}, state-centroid fallbacks: {centroid_fallbacks}).'
            )
        )
