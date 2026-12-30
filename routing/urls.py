from django.urls import path

from .views import FuelRouteAPIView, HealthCheckView, route_map_view

urlpatterns = [
    path('health/', HealthCheckView.as_view(), name='health-check'),
    path('route/', FuelRouteAPIView.as_view(), name='fuel-route'),
    path('map/', route_map_view, name='route-map'),
]
