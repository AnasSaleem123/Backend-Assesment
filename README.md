# USA Fuel Route Optimizer API

A high-performance **Django 6.1.4** & **Django REST Framework** API that calculates the optimal driving route between any two US locations, identifies the most cost-effective fuel stops within a **500-mile vehicle range**, and computes the total fuel cost assuming **10 MPG**.

- **Loom Demo Video:** https://www.loom.com/share/3cae37561add4864a553a05a5cd86978

---

## Route & Fuel Visualization

![Route Visualization](media/route-visualization.png)

---

## System Flow & Architecture

1. **One-Time CSV Ingestion & Geocoding (`manage.py load_fuel_prices`)**
   - Parses `fuel-prices-for-be-assessment.csv` (8,151 rows), trims whitespace, and deduplicates by `OPIS Truckstop ID` keeping the **lowest retail price** (`6,738` unique truckstops).
   - Geocodes stations offline using `geonamescache` + GeoNames `US.zip` (`29,500+` US postal places) with Nominatim/state-centroid fallback, storing `6,626` US stations in SQLite (`FuelStation`).
   - Eliminates CSV parsing and bulk geocoding from request-time latency.

2. **Zero-Call / Cached Location Resolution (`routing/services/geocoding.py`)**
   - Accepts `City, ST` strings or `lat,lon` coordinates for `start` and `finish`.
   - Resolves standard US cities locally in `< 1 ms` (`0` external calls), falling back to SQLite-cached Nominatim only for unknown addresses.

3. **Single-Call Routing (`routing/services/osrm.py`)**
   - Makes **1 single HTTP call** to the free **OSRM** routing engine (`router.project-osrm.org`) to retrieve total driving distance, estimated duration, and full GeoJSON `LineString` geometry.

4. **Spatial Corridor Search (`routing/services/optimizer.py`)**
   - Indexes all `6,626` stations in a 3D ECEF `scipy.spatial.cKDTree` in memory.
   - Queries stations within a 15-mile corridor of the route in a few milliseconds (automatically widening to 30/60/120 miles on sparse stretches) and projects each candidate onto its nearest route milepost.

5. **500-Mile / 10 MPG Minimum-Cost Optimizer**
   - Models a **500-mile max range** (**50-gallon** tank at **10 MPG**).
   - At each stop, looks ahead 500 miles:
     - If a cheaper station exists within 500 miles, buys **only enough fuel** to reach the first cheaper station.
     - Otherwise, fills up (or buys just enough to reach the destination if `< 500` miles remain) and advances to the cheapest reachable station ahead.
   - Returns exact `total_gallons`, `total_fuel_cost`, ordered `fuel_stops`, `route_geojson`, and an interactive `map_url`.

---

## Setup & Usage (with `uv`)

```bash
uv sync
uv run python manage.py migrate
uv run python manage.py load_fuel_prices --skip-nominatim
uv run python manage.py runserver
```

### API Endpoints
- `GET /api/health/` — Health check and loaded station count.
- `POST /api/route/` (or `GET /api/route/?start=Austin, TX&finish=Chicago, IL`)
  ```json
  {
    "start": "Austin, TX",
    "finish": "Chicago, IL"
  }
  ```
- `GET /api/map/?start=Austin, TX&finish=Chicago, IL` — Interactive Leaflet.js map view.

### Run Tests
```bash
uv run python manage.py test routing
```
