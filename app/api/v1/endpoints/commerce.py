"""Lists the storefront needs for its dropdowns. Currencies are under /currencies (public list, Super Admin add / switch on or off)."""
import pycountry
from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(tags=["Commerce"])


class Country(BaseModel):
    code: str
    name: str


class CountryList(BaseModel):
    items: list[Country]


@router.get("/countries", response_model=CountryList, summary="Countries a seller can ship to and a buyer can be in (public)",
            description="ISO 3166 two-letter codes: the values of `shipping_countries`, `?country=` and `current_country`.")
def countries():
    rows = sorted(pycountry.countries, key=lambda c: getattr(c, "common_name", c.name))
    return {"items": [{"code": c.alpha_2, "name": getattr(c, "common_name", c.name)} for c in rows]}
