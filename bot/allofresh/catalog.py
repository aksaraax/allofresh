from __future__ import annotations

from dataclasses import dataclass


def _to_int(value: object) -> int:
    """Coerce a possibly-None / string / float value to int, defaulting to 0."""
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    try:
        s = str(value).strip()
        if not s:
            return 0
        return int(float(s))
    except (ValueError, TypeError):
        return 0


@dataclass
class Product:
    id: int | None
    sku: str
    name: str
    price: int
    final_price: int
    stock: int
    image: str = ""
    discount_percent: int = 0

    @property
    def has_discount(self) -> bool:
        return self.final_price < self.price or self.discount_percent > 0


def _extract_discount(raw: dict) -> int:
    """Pull level-0 discount_percent from store_group_information defensively."""
    try:
        sgi = raw.get("store_group_information")
        if not isinstance(sgi, dict):
            return 0
        infos = sgi.get("store_informations")
        if not isinstance(infos, list) or not infos:
            return 0
        first = infos[0]
        if not isinstance(first, dict):
            return 0
        tiers = first.get("price_tier")
        if not isinstance(tiers, list):
            return 0
        for tier in tiers:
            if isinstance(tier, dict) and _to_int(tier.get("level")) == 0:
                return _to_int(tier.get("discount_percent"))
    except (AttributeError, TypeError, IndexError):
        return 0
    return 0


def parse_products(resp: dict) -> list[Product]:
    if not isinstance(resp, dict):
        return []
    data = resp.get("data")
    if not isinstance(data, dict):
        return []
    raw_products = data.get("products")
    if not isinstance(raw_products, list):
        return []

    products: list[Product] = []
    for raw in raw_products:
        if not isinstance(raw, dict):
            continue
        raw_id = raw.get("id")
        pid = _to_int(raw_id) if raw_id is not None else None
        price = _to_int(raw.get("price") or raw.get("final_price") or 0)
        final_price = _to_int(raw.get("final_price") or raw.get("price") or 0)
        stock = _to_int(raw.get("stock") or 0)
        image = raw.get("image") or ""
        products.append(
            Product(
                id=pid,
                sku=str(raw.get("sku") or ""),
                name=str(raw.get("name") or ""),
                price=price,
                final_price=final_price,
                stock=stock,
                image=str(image),
                discount_percent=_extract_discount(raw),
            )
        )
    return products


def total_count(resp: dict) -> int:
    if isinstance(resp, dict):
        data = resp.get("data")
        if isinstance(data, dict):
            toolbar = data.get("toolbar_info")
            if isinstance(toolbar, dict) and toolbar.get("product_total") is not None:
                return _to_int(toolbar.get("product_total"))
    return len(parse_products(resp))


def format_rupiah(n: int) -> str:
    n = _to_int(n)
    sign = "-" if n < 0 else ""
    return f"{sign}Rp{abs(n):,}".replace(",", ".")


def format_products(products: list[Product], limit: int = 20) -> str:
    if not products:
        return "Tidak ada produk."
    lines: list[str] = []
    for p in products[:limit]:
        name = p.name if len(p.name) <= 40 else p.name[:40]
        line = f"{name} — {format_rupiah(p.final_price)}"
        if p.has_discount:
            line += f" (coret {format_rupiah(p.price)}, -{p.discount_percent}%)"
        line += f" · stok {p.stock}"
        lines.append(line)
    return "\n".join(lines)
