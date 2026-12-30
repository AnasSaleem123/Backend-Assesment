from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from routing.models import FuelStation
from routing.services.optimizer import invalidate_station_index, optimize_fuel_stops


class FuelOptimizerTests(TestCase):
    def setUp(self):
        invalidate_station_index()
        # Create a 1,200-mile east-west corridor along latitude 35.0
        # At lat 35.0, 1 deg lon ~= 56.6 miles.
        # Stations placed every ~200 miles (~3.53 deg lon) with varying prices.
        stations = [
            (1, 'Start Cheap', '3.00', 35.0, -100.0, 3.00),
            (2, 'Stop Expensive', '3.80', 35.0, -96.5, 3.80),
            (3, 'Stop Cheaper', '2.75', 35.0, -93.0, 2.75),
            (4, 'Stop Mid', '3.10', 35.0, -89.5, 3.10),
            (5, 'Stop Final Cheap', '2.60', 35.0, -86.0, 2.60),
            (6, 'Near End', '3.50', 35.0, -82.5, 3.50),
        ]
        for opis_id, name, addr, lat, lon, price in stations:
            FuelStation.objects.create(
                opis_id=opis_id,
                name=name,
                address=addr,
                city='TestCity',
                state='TX',
                rack_id=100,
                retail_price=price,
                latitude=lat,
                longitude=lon,
            )

    def tearDown(self):
        invalidate_station_index()

    def test_long_route_respects_500_mile_range_and_minimizes_cost(self):
        # Route from (-100.0, 35.0) to (-80.0, 35.0) ~= 1132 miles
        coords = [[-100.0 + i * 0.5, 35.0] for i in range(41)]
        total_miles = 1132.0

        result = optimize_fuel_stops(coords, total_miles)
        stops = result['fuel_stops']

        self.assertGreaterEqual(len(stops), 3)
        self.assertAlmostEqual(result['total_gallons'], total_miles / 10.0, places=2)
        self.assertAlmostEqual(
            sum(s['gallons_purchased'] for s in stops),
            total_miles / 10.0,
            places=1,
        )

        # Verify no gap between stops exceeds 500 miles
        prev_mile = 0.0
        for s in stops:
            self.assertLessEqual(s['milepost'] - prev_mile, 500.0)
            prev_mile = s['milepost']
        self.assertLessEqual(total_miles - prev_mile, 500.0)

        # Verify expensive station ($3.80) was skipped in favor of $3.00 -> $2.75
        stop_names = [s['name'] for s in stops]
        self.assertNotIn('Stop Expensive', stop_names)
        self.assertIn('Stop Cheaper', stop_names)
        self.assertIn('Stop Final Cheap', stop_names)


class FuelRouteAPITests(TestCase):
    def setUp(self):
        invalidate_station_index()
        self.client = APIClient()
        FuelStation.objects.create(
            opis_id=101,
            name='Austin Truckstop',
            address='I-35',
            city='Austin',
            state='TX',
            rack_id=1,
            retail_price=2.95,
            latitude=30.2672,
            longitude=-97.7431,
        )
        FuelStation.objects.create(
            opis_id=102,
            name='Dallas Truckstop',
            address='I-35',
            city='Dallas',
            state='TX',
            rack_id=2,
            retail_price=3.10,
            latitude=32.7767,
            longitude=-96.7970,
        )

    def tearDown(self):
        invalidate_station_index()

    def test_health_endpoint(self):
        resp = self.client.get('/api/health/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['stations_loaded'], 2)

    def test_missing_params_returns_400(self):
        resp = self.client.post('/api/route/', {'start': 'Austin, TX'}, format='json')
        self.assertEqual(resp.status_code, 400)

    @patch('routing.views.get_osrm_route')
    def test_route_post_returns_plan_and_map(self, mock_osrm):
        mock_osrm.return_value = {
            'distance_miles': 195.0,
            'duration_seconds': 10800.0,
            'coordinates': [
                [-97.7431, 30.2672],
                [-97.1467, 31.5493],
                [-96.7970, 32.7767],
            ],
        }
        resp = self.client.post(
            '/api/route/',
            {'start': 'Austin, TX', 'finish': 'Dallas, TX'},
            format='json',
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['route']['total_distance_miles'], 195.0)
        self.assertEqual(data['route']['total_gallons'], 19.5)
        self.assertEqual(data['route']['external_api_calls'], 1)
        self.assertEqual(len(data['fuel_stops']), 1)
        self.assertAlmostEqual(data['route']['total_fuel_cost'], 19.5 * 2.95, places=2)
        self.assertIn('map_url', data)
        self.assertEqual(data['route_geojson']['geometry']['type'], 'LineString')
