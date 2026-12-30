import requests

OSRM_ROUTE_URL = 'https://router.project-osrm.org/route/v1/driving'
METERS_PER_MILE = 1609.344


def get_osrm_route(
    start_lat: float,
    start_lon: float,
    finish_lat: float,
    finish_lon: float,
) -> dict:
    """
    Fetch a driving route between two US coordinates using a single OSRM API call.
    Returns distance_miles, duration_seconds, and GeoJSON coordinates [[lon, lat], ...].
    """
    url = f'{OSRM_ROUTE_URL}/{start_lon},{start_lat};{finish_lon},{finish_lat}'
    resp = requests.get(
        url,
        params={
            'overview': 'full',
            'geometries': 'geojson',
            'steps': 'false',
        },
        timeout=15,
    )
    resp.raise_for_status()
    payload = resp.json()

    if payload.get('code') != 'Ok' or not payload.get('routes'):
        raise ValueError(f'OSRM routing failed: {payload.get("message", "No route found")}')

    route = payload['routes'][0]
    return {
        'distance_miles': route['distance'] / METERS_PER_MILE,
        'duration_seconds': route['duration'],
        'coordinates': route['geometry']['coordinates'],
    }
