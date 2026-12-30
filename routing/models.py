from django.db import models


class FuelStation(models.Model):
    """Deduplicated US truckstop fuel station with geocoded coordinates."""

    opis_id = models.IntegerField(unique=True, db_index=True)
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=128)
    state = models.CharField(max_length=16, db_index=True)
    rack_id = models.IntegerField()
    retail_price = models.FloatField(db_index=True)
    latitude = models.FloatField(db_index=True)
    longitude = models.FloatField(db_index=True)

    class Meta:
        ordering = ['retail_price', 'opis_id']

    def __str__(self) -> str:
        return f'{self.name} ({self.city}, {self.state}) - ${self.retail_price:.3f}'


class LocationCache(models.Model):
    """Cached geocoding results for US start/finish queries."""

    query = models.CharField(max_length=255, unique=True, db_index=True)
    latitude = models.FloatField()
    longitude = models.FloatField()
    display_name = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f'{self.query} -> ({self.latitude}, {self.longitude})'
