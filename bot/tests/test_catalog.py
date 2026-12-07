from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from bot.allofresh.catalog import (
    Product,
    format_products,
    format_rupiah,
    parse_products,
    total_count,
)

SAMPLE = {
    "meta": {"http_status": 200},
    "data": {
        "toolbar_info": {"product_total": 65},
        "products": [
            {
                "id": 1490534,
                "sku": "15010A18001001",
                "name": "Ultra Milk Susu UHT Full Cream 1 lt",
                "type": "Simple",
                "final_price": 20800,
                "min_price": 20800,
                "max_price": 22800,
                "price": 22800,
                "image": "https://.../x.jpg",
                "stock": 31,
                "max_sale_qty": 31,
                "store_group_information": {
                    "stock": 31,
                    "store_informations": [
                        {
                            "code": "83559",
                            "stock": 31,
                            "price_tier": [
                                {
                                    "level": 0,
                                    "price": 20800,
                                    "campaign_code": "Flush_Out_20261120",
                                    "discount_percent": 9,
                                },
                                {"level": 1, "price": 22800, "discount_percent": 0},
                            ],
                        }
                    ],
                },
            }
        ],
    },
}


def test_parse_products_sample():
    products = parse_products(SAMPLE)
    assert len(products) == 1
    p = products[0]
    assert p.price == 22800
    assert p.final_price == 20800
    assert p.stock == 31
    assert p.discount_percent == 9
    assert p.has_discount is True
    assert p.id == 1490534
    assert p.sku == "15010A18001001"


def test_parse_products_empty():
    assert parse_products({}) == []
    assert parse_products({"data": {}}) == []


def test_format_rupiah():
    assert format_rupiah(20800) == "Rp20.800"
    assert format_rupiah(0) == "Rp0"
    assert format_rupiah(1500000) == "Rp1.500.000"


def test_total_count():
    assert total_count(SAMPLE) == 65
    assert total_count({}) == 0


def test_format_products():
    assert format_products([]) == "Tidak ada produk."
    out = format_products(parse_products(SAMPLE))
    assert "Ultra Milk Susu UHT Full Cream 1 lt" in out
    assert "Rp20.800" in out


def test_no_discount_product():
    p = Product(id=1, sku="x", name="Item", price=1000, final_price=1000, stock=5)
    assert p.has_discount is False
    out = format_products([p])
    assert "coret" not in out
