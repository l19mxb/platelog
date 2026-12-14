"""Camera-reported movement and photographed side are separate observations."""

import json


# Stored metadata originates in the bounded camera request. Keep the standalone
# helper bounded too, including malformed imported data.
# ASCII JSON serialization can expand characters from the original request.
MAX_METADATA_LENGTH = 6 * 13 * 1024 * 1024


def packet_view(metadata: str) -> str:
    """Return a normalized view without inferring it from movement direction."""
    if not isinstance(metadata, str) or len(metadata) > MAX_METADATA_LENGTH:
        return "unknown"
    try:
        packet = json.loads(metadata)
    except (ValueError, RecursionError):
        return "unknown"
    if not isinstance(packet, dict):
        return "unknown"
    vehicle = packet.get("vehicle_info")
    if not isinstance(vehicle, dict):
        return "unknown"
    for key, value in vehicle.items():
        if len(key) == 4 and key.casefold() == "view":
            if not isinstance(value, str):
                return "unknown"
            normalized = value.strip()
            if len(normalized) > 5:
                return "unknown"
            normalized = normalized.casefold()
            return {"front": "front", "rear": "rear", "back": "rear"}.get(normalized, "unknown")
    return "unknown"
