import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from bot.allofresh.address import (
    GeoResult,
    build_address_payload,
    local_phone,
    parse_nominatim,
)

SAMPLE = [
    {
        "lat": "-6.2906",
        "lon": "106.7915",
        "display_name": "Lebak Bulus, Cilandak, Kota Jakarta Selatan, Daerah Khusus Ibukota Jakarta, 12430, Indonesia",
        "address": {
            "road": "Jalan Lebak Bulus",
            "suburb": "Lebak Bulus",
            "city": "Kota Jakarta Selatan",
            "postcode": "12430",
            "state": "Daerah Khusus Ibukota Jakarta",
        },
    }
]


def test_parse_nominatim_maps_fields():
    geo = parse_nominatim(SAMPLE)
    assert geo is not None
    assert geo.lat == -6.2906
    assert geo.lng == 106.7915
    assert geo.street == "Jalan Lebak Bulus"
    assert geo.city == "Kota Jakarta Selatan"
    assert geo.district == "Lebak Bulus"
    assert geo.postcode == "12430"
    assert geo.region == "Daerah Khusus Ibukota Jakarta"
    assert geo.place_name == "Lebak Bulus"
    assert geo.display_name.startswith("Lebak Bulus")


def test_parse_nominatim_empty():
    assert parse_nominatim([]) is None


def test_local_phone():
    assert local_phone("+6285136388945") == "085136388945"
    assert local_phone("6285136388945") == "085136388945"
    assert local_phone("085136388945") == "085136388945"
    assert local_phone("85136388945") == "085136388945"


def test_build_address_payload():
    geo = GeoResult(
        lat=-6.29,
        lng=106.79,
        display_name="Jalan Lebak Bulus, Lebak Bulus, Kota Jakarta Selatan, 12430",
        street="Jalan Lebak Bulus",
        city="Kota Jakarta Selatan",
        district="Lebak Bulus",
        postcode="12430",
        region="Daerah Khusus Ibukota Jakarta",
        place_name="Lebak Bulus",
    )
    data = build_address_payload(
        geo, "Aksara", "Aksara", "+6285136388945", customer_id=42, label="Rumah"
    )

    for key in (
        "id",
        "customer_id",
        "region",
        "region_id",
        "country_id",
        "street",
        "telephone",
        "postcode",
        "city",
        "firstname",
        "lastname",
        "custom_attributes",
        "default_shipping",
        "default_billing",
    ):
        assert key in data

    assert isinstance(data["street"], list)
    assert len(data["street"]) == 2
    assert data["telephone"] == "085136388945"
    assert data["firstname"] == "Aksara"
    assert data["lastname"] == "Aksara"
    assert data["default_shipping"] is True
    assert data["default_billing"] is True
    assert data["country_id"] == "ID"

    attrs = {a["attribute_code"]: a["value"] for a in data["custom_attributes"]}
    assert attrs["latitude"] == "-6.29"
    assert attrs["longitude"] == "106.79"
    assert isinstance(attrs["latitude"], str)
    assert isinstance(attrs["longitude"], str)
    assert attrs["district"] == "Kec. Lebak Bulus"
    assert isinstance(attrs["district"], str)
