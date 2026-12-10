"""Country codes (ISO 3166 alpha-2) and the stored list form ",IN,US,"."""
import pycountry


def country_code(value) -> str | None:
    """"in", "IND" or "India" -> "IN"; None for anything that is not a country."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return pycountry.countries.lookup(value.strip()).alpha_2
    except LookupError:
        return None


def encode_countries(codes: list[str] | None) -> str | None:
    unique = sorted(set(codes or []))
    return f",{','.join(unique)}," if unique else None


def decode_countries(stored) -> list[str]:
    return [code for code in stored.split(",") if code] if isinstance(stored, str) else []
