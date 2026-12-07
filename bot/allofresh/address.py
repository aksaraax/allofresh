"""Address geocoding + AlloFresh address payload builder.

The pure functions (``parse_nominatim``, ``local_phone``, ``build_address_payload``)
have no network dependency and are unit-testable offline. Only :func:`geocode`
touches the network, via ``httpx``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # import kept out of runtime for the pure functions' sake
    import httpx


@dataclass
class GeoResult:
    lat: float
    lng: float
    display_name: str
    street: str = ""
    city: str = ""
    district: str = ""
    postcode: str = ""
    region: str = ""
    place_name: str = ""


def parse_nominatim(results: list[dict]) -> GeoResult | None:
    """Map an OpenStreetMap Nominatim search response to a :class:`GeoResult`.

    Expects ``format=jsonv2`` with ``addressdetails=1``. Returns ``None`` when the
    list is empty.
    """
    if not results:
        return None
    top = results[0]
    addr = top.get("address") or {}
    display_name = str(top.get("display_name") or "")
    street = addr.get("road") or ""
    city = addr.get("city") or addr.get("town") or addr.get("county") or ""
    district = (
        addr.get("suburb")
        or addr.get("village")
        or addr.get("city_district")
        or addr.get("neighbourhood")
        or ""
    )
    postcode = addr.get("postcode") or ""
    region = addr.get("state") or ""
    place_name = (
        addr.get("suburb")
        or addr.get("road")
        or (display_name.split(",")[0].strip() if display_name else "")
    )
    return GeoResult(
        lat=float(top.get("lat")),
        lng=float(top.get("lon")),
        display_name=display_name,
        street=street,
        city=city,
        district=district,
        postcode=postcode,
        region=region,
        place_name=place_name,
    )


def local_phone(phone: str) -> str:
    """Convert a phone number to the local Indonesian form (``085...``).

    ``+6285...`` / ``6285...`` / ``85...`` / ``085...`` all become ``085...``.
    Keeps digits only otherwise.
    """
    digits = "".join(ch for ch in phone if ch.isdigit())
    if digits.startswith("62"):
        digits = digits[2:]
    if not digits.startswith("0"):
        digits = "0" + digits
    return digits


def build_address_payload(
    geo: GeoResult,
    firstname: str,
    lastname: str,
    phone: str,
    customer_id: int | None,
    label: str = "Rumah",
) -> dict:
    """Build the inner ``addressData`` object for ``PUT .../transcustomer/me/address``.

    Not wrapped in ``{"addressData": ...}`` -- the API layer wraps it.
    """
    full_address = geo.display_name or geo.street
    place_street = ", ".join(p for p in (geo.district, geo.city, geo.region) if p)
    district = geo.district
    if district and not district.startswith("Kec."):
        district = "Kec. " + district
    return {
        "id": None,
        "customer_id": customer_id,
        "region": {
            "region_code": None,
            "region": geo.region,
            "region_id": None,
        },
        "region_id": None,
        "country_id": "ID",
        "street": [full_address, ""],
        "telephone": local_phone(phone),
        "postcode": geo.postcode,
        "city": geo.city,
        "firstname": firstname,
        "lastname": lastname,
        "custom_attributes": [
            {"attribute_code": "address_place_name", "value": geo.place_name},
            {"attribute_code": "address_tag", "value": "Other"},
            {"attribute_code": "address_tag_label", "value": label},
            {"attribute_code": "address_place_street", "value": place_street},
            {"attribute_code": "latitude", "value": str(geo.lat)},
            {"attribute_code": "longitude", "value": str(geo.lng)},
            {"attribute_code": "district", "value": district},
        ],
        "default_shipping": True,
        "default_billing": True,
    }


def _parse_google(data: dict) -> GeoResult | None:
    results = (data or {}).get("results") or []
    if not results:
        return None
    top = results[0]
    loc = ((top.get("geometry") or {}).get("location")) or {}
    comps = top.get("address_components") or []

    def pick(*types: str) -> str:
        for want in types:
            for comp in comps:
                if want in (comp.get("types") or []):
                    return comp.get("long_name") or ""
        return ""

    street = pick("route")
    city = pick("administrative_area_level_2", "locality")
    district = pick("administrative_area_level_3", "sublocality")
    postcode = pick("postal_code")
    region = pick("administrative_area_level_1")
    display_name = top.get("formatted_address") or ""
    place_name = district or street or (display_name.split(",")[0].strip() if display_name else "")
    try:
        lat = float(loc.get("lat"))
        lng = float(loc.get("lng"))
    except (TypeError, ValueError):
        return None
    return GeoResult(
        lat=lat,
        lng=lng,
        display_name=display_name,
        street=street,
        city=city,
        district=district,
        postcode=postcode,
        region=region,
        place_name=place_name,
    )


async def geocode(
    keyword: str,
    *,
    geocoder: str = "nominatim",
    google_api_key: str = "",
    timeout: float = 15.0,
    client: httpx.AsyncClient | None = None,
) -> GeoResult | None:
    """Turn an address keyword into a :class:`GeoResult`.

    Never raises for a not-found; returns ``None`` on any error or empty result.
    """
    import httpx

    use_google = geocoder == "google" and google_api_key
    owns_client = client is None
    if owns_client:
        client = httpx.AsyncClient(timeout=timeout)
    try:
        if use_google:
            r = await client.get(
                "https://maps.googleapis.com/maps/api/geocode/json",
                params={"address": keyword, "key": google_api_key, "region": "id"},
            )
            r.raise_for_status()
            return _parse_google(r.json())
        r = await client.get(
            "https://nominatim.openstreetmap.org/search",
            params={
                "q": keyword,
                "format": "jsonv2",
                "addressdetails": 1,
                "limit": 1,
                "countrycodes": "id",
            },
            headers={"User-Agent": "allofresh-bot/1.0 (geocoder)"},
        )
        r.raise_for_status()
        return parse_nominatim(r.json())
    except Exception:
        return None
    finally:
        if owns_client:
            await client.aclose()
