from rest_framework import serializers


class RouteRequestSerializer(serializers.Serializer):
    start = serializers.CharField(
        max_length=255,
        help_text='Starting US location (e.g., "Austin, TX" or "30.2672,-97.7431").',
    )
    finish = serializers.CharField(
        max_length=255,
        help_text='Destination US location (e.g., "Chicago, IL" or "41.8781,-87.6298").',
    )
