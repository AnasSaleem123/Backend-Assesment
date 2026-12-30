import json
from urllib.parse import urlencode

from django.shortcuts import render
from django.urls import reverse
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from routing.models import FuelStation
from routing.serializers import RouteRequestSerializer
from routing.services.geocoding import geocode_us_location
from routing.services.optimizer import MAX_RANGE_MILES, VEHICLE_MPG, optimize_fuel_stops
from routing.services.osrm import get_osrm_route


def _compute_route_plan(start_query: str, finish_query: str) -> dict:
    start_lat, start_lon, start_display, start_calls = geocode_us_location(start_query)
    finish_lat, finish_lon, finish_display, finish_calls = geocode_us_location(finish_query)

    osrm_data = get_osrm_route(start_lat, start_lon, finish_lat, finish_lon)
    osrm_calls = 1

    total_miles = round(osrm_data['distance_miles'], 2)
    duration_minutes = round(osrm_data['duration_seconds'] / 60.0, 1)

    opt = optimize_fuel_stops(osrm_data['coordinates'], osrm_data['distance_miles'])

    return {
        'start': {
            'query': start_query,
            'display_name': start_display,
            'latitude': start_lat,
            'longitude': start_lon,
        },
        'finish': {
            'query': finish_query,
            'display_name': finish_display,
            'latitude': finish_lat,
            'longitude': finish_lon,
        },
        'route': {
            'total_distance_miles': total_miles,
            'estimated_duration_minutes': duration_minutes,
            'vehicle_range_miles': int(MAX_RANGE_MILES),
            'vehicle_mpg': int(VEHICLE_MPG),
            'total_gallons': opt['total_gallons'],
            'total_fuel_cost': opt['total_fuel_cost'],
            'corridor_miles': opt['corridor_miles'],
            'external_api_calls': start_calls + finish_calls + osrm_calls,
        },
        'fuel_stops': opt['fuel_stops'],
        'route_geojson': {
            'type': 'Feature',
            'geometry': {
                'type': 'LineString',
                'coordinates': osrm_data['coordinates'],
            },
            'properties': {
                'total_distance_miles': total_miles,
                'total_fuel_cost': opt['total_fuel_cost'],
            },
        },
    }


class HealthCheckView(APIView):
    """Quick health check showing loaded fuel station count."""

    def get(self, request):
        return Response({
            'status': 'ok',
            'stations_loaded': FuelStation.objects.count(),
        })


class FuelRouteAPIView(APIView):
    """
    Compute the optimal route and cost-effective fuel stops between two US locations.
    Supports both GET (?start=...&finish=...) and POST ({"start": ..., "finish": ...}).
    """

    def get(self, request):
        return self._handle(request, request.query_params)

    def post(self, request):
        return self._handle(request, request.data)

    def _handle(self, request, raw_data):
        serializer = RouteRequestSerializer(data=raw_data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        start_query = serializer.validated_data['start']
        finish_query = serializer.validated_data['finish']

        try:
            result = _compute_route_plan(start_query, finish_query)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:
            return Response(
                {'error': f'Routing service error: {exc}'},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        map_params = urlencode({'start': start_query, 'finish': finish_query})
        result['map_url'] = request.build_absolute_uri(f'{reverse("route-map")}?{map_params}')
        return Response(result, status=status.HTTP_200_OK)


def route_map_view(request):
    """Render an interactive Leaflet map of the route and optimal fuel stops."""
    start_query = request.GET.get('start', '').strip()
    finish_query = request.GET.get('finish', '').strip()

    if not start_query or not finish_query:
        return render(
            request,
            'routing/map.html',
            {'error': 'Provide ?start=...&finish=... query parameters to render a route map.'},
            status=400,
        )

    try:
        plan = _compute_route_plan(start_query, finish_query)
    except Exception as exc:
        return render(request, 'routing/map.html', {'error': str(exc)}, status=400)

    return render(
        request,
        'routing/map.html',
        {
            'plan': plan,
            'plan_json': json.dumps(plan),
        },
    )
