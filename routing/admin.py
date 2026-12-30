from django.contrib import admin

from .models import FuelStation, LocationCache

admin.site.register(FuelStation)
admin.site.register(LocationCache)
