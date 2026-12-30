def validate_coordinate_pair(
    latitude: float | None,
    longitude: float | None,
) -> None:
    if (latitude is None) != (longitude is None):
        raise ValueError("latitude and longitude must be provided together")