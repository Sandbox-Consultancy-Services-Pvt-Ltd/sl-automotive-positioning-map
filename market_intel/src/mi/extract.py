"""Deterministic structured extraction + pydantic validation. Never invents values: null when absent."""
import json
import re
from typing import Optional

from pydantic import BaseModel, Field, ValidationError

from mi.clean import sha256

PRICE_RANGE = (1_000_000, 150_000_000)   # LKR, same bounds as datasets.qa
PRICE_RE = re.compile(r"(?:Rs\.?|LKR|රු\.?)\s?([\d][\d,]*(?:\.\d+)?)\s*(Mn|million|M)?", re.I)


class VehicleRecord(BaseModel):
    company: str
    brand: Optional[str] = None
    model: Optional[str] = None
    variant: Optional[str] = None
    body_type: Optional[str] = None
    powertrain: list[str] = Field(default_factory=list)
    engine_displacement_cc: Optional[int] = None
    max_torque: Optional[str] = None
    fuel_tank_l: Optional[int] = None
    features: list[str] = Field(default_factory=list)
    brochure_urls: list[str] = Field(default_factory=list)
    price: Optional[float] = None
    currency: Optional[str] = None
    price_type: str = "not_published"   # advertised | estimated | not_published
    price_note: Optional[str] = None
    source_url: str
    description: Optional[str] = None


def _price(text: str):
    m = PRICE_RE.search(text)
    if not m:
        return None
    val = float(m.group(1).replace(",", ""))
    if m.group(2):
        val *= 1_000_000
    val = float(round(val))
    # a bare "Rs. 100" or "500 Nm" next to a currency word is not a vehicle price: only brand-new-vehicle amounts are kept
    return val if PRICE_RANGE[0] <= val <= PRICE_RANGE[1] else None


def extract_vehicle(company, brand, url, title, text, pdf_links, body_type=None):
    """Return (VehicleRecord, payload_json) or None when the page is not a usable vehicle page."""
    if not title:
        return None
    low = text.lower()
    pt = [k for k, pat in (("hybrid", r"\bhybrid\b"), ("electric", r"\b(bev|battery electric|electric vehicle)\b"),
                           ("diesel", r"\bdiesel\b"), ("petrol", r"\bpetrol\b|\bgasoline\b"),
                           ("turbo", r"\bturbo")) if re.search(pat, low)]
    cc = re.search(r"(\d[\d,]{2,5})\s*cc", text, re.I)
    tq = re.search(r"(\d+\s*(?:nm|n·m|n\.m)\s*@\s*[\d\-]+\s*rpm)", text, re.I)
    tank = re.search(r"(\d{2,3})\s*L\s+Fuel Tank", text, re.I)
    price = _price(text)
    desc = next((ln for ln in text.split("\n") if len(ln) > 80), None)
    try:
        rec = VehicleRecord(
            company=company, brand=brand, model=title.title() if title.isupper() else title,
            body_type=body_type, powertrain=pt,
            engine_displacement_cc=int(cc.group(1).replace(",", "")) if cc else None,
            max_torque=tq.group(1) if tq else None, fuel_tank_l=int(tank.group(1)) if tank else None,
            brochure_urls=list(pdf_links), price=price, currency="LKR" if price else None,
            price_type="advertised" if price else "not_published", source_url=url, description=desc)
    except ValidationError:
        return None
    return rec, json.dumps(rec.model_dump(), sort_keys=True, ensure_ascii=False)


def record_hash(payload: str) -> str:
    return sha256(payload)
