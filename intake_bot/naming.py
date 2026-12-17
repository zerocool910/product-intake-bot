"""Printed name, price cipher and AC/EXP/CA SKU preview.

Implements docs/product-naming-convention.md. The accounting app generates
the authoritative values on import; this exists so staff can see, at confirm
time, exactly what tag text their answers will produce.
"""

from __future__ import annotations

from .catalog import Brand, Catalog, Code


class NamingError(ValueError):
    pass


def encode_cipher(catalog: Catalog, hjb: float) -> str:
    """HJB in thousands (last 3 digits dropped, not rounded), digit-substituted."""
    thousands = int(round(hjb)) // 1000
    return "".join(catalog.cipher[d] for d in str(thousands))


def decode_cipher(catalog: Catalog, letters: str) -> int | None:
    """Tag letters -> HJB in Rupiah (accurate to the nearest Rp1,000)."""
    reverse = {v: k for k, v in catalog.cipher.items()}
    try:
        return int("".join(reverse[c] for c in letters.strip().upper())) * 1000
    except (KeyError, ValueError):
        return None


def _check_descriptor_order(dial: Code | None, index: Code | None, crown: Code | None,
                            index_color: Code | None = None) -> None:
    """The index segment is an index type and/or an index colour (accounting b7e4b25)."""
    segment = index or index_color
    if segment and not dial:
        raise NamingError("index_type / index_color need dial_color (Unique Descriptor is cumulative: "
                          "dial → index → crown)")
    if crown and not segment:
        raise NamingError("crown_color needs index_type or index_color (Unique Descriptor is cumulative: "
                          "dial → index → crown)")


def descriptor_for_name(dial: Code | None, index: Code | None, crown: Code | None,
                        bezel: Code | None = None, index_color: Code | None = None) -> str:
    """Unique Descriptor, highest order first: bezel, dial, index, crown. The bezel comes
    first and stands alone (owner, 2026-12); dial -> index -> crown stay cumulative."""
    _check_descriptor_order(dial, index, crown, index_color)
    parts = []
    if bezel:
        parts.append(f"bz{bezel.code}")
    if dial:
        parts.append(f"di{dial.code}")
    if index or index_color:   # type and colour join with a hyphen: idxBTN-RSG
        parts.append("idx" + "-".join(c.code for c in (index, index_color) if c))
    if crown:
        parts.append(f"cr{crown.code}")
    return "-".join(parts)


def descriptor_for_sku(dial: Code | None, index: Code | None, crown: Code | None,
                       bezel: Code | None = None, index_color: Code | None = None) -> str:
    _check_descriptor_order(dial, index, crown, index_color)
    out = f"bz{bezel.number}" if bezel else ""
    if dial:
        out += f"di{dial.number}"
    if index or index_color:   # type code (letters) then colour number (digits): idxBTN20
        out += "idx" + (index.code if index else "") + (index_color.number if index_color else "")
    if crown:
        out += f"cr{crown.number}"
    return out


def name_sku(brand: Brand, manufacturer_sku: str | None, ref_code: str | None) -> str | None:
    """The {SKU} printed in a name: the owner's ref code for AC/EXP/CA (e.g. 1007),
    otherwise the manufacturer SKU (e.g. SRPD53K1). Not the long built SKU."""
    return ref_code if brand.uses_generated_sku else manufacturer_sku


def watch_name(catalog: Catalog, brand: Brand, sku: str, strap_type: Code, strap_color: Code,
               case_color: Code, gender: Code, hjb: float, dial: Code | None = None,
               index: Code | None = None, crown: Code | None = None, bezel: Code | None = None,
               index_color: Code | None = None) -> str:
    """{Brand} {SKU} {Strap Type} {Strap Color} Bd {Case} {Descriptor}. {Gender} - {Cipher}"""
    descriptor = descriptor_for_name(dial, index, crown, bezel, index_color)
    middle = f"{brand.printed} {sku} {strap_type.code} {strap_color.code} Bd {case_color.code}"
    if descriptor:
        middle += f" {descriptor}"
    return f"{middle}. {gender.code} - {encode_cipher(catalog, hjb)}"


def clock_name(catalog: Catalog, brand: Brand, sku: str, case_color: Code, hjb: float) -> str:
    """{Brand} JD {SKU / Ref Code} Bd {Case} - {Cipher}. "JD" is fixed text, like "Bd"."""
    return f"{brand.printed} JD {sku} Bd {case_color.code} - {encode_cipher(catalog, hjb)}"


def generated_sku(brand: Brand, ref_code: str, strap_type: Code, strap_color: Code, case_color: Code,
                  gender: Code, dial: Code | None = None, index: Code | None = None,
                  crown: Code | None = None, bezel: Code | None = None,
                  index_color: Code | None = None) -> str:
    """{BrandCode}{RefCode}{StrapType}{StrapColor#}C{CaseColor#}{Gender}{descriptor}"""
    return (f"{brand.printed}{ref_code}{strap_type.code}{strap_color.number}C{case_color.number}"
            f"{gender.code}{descriptor_for_sku(dial, index, crown, bezel, index_color)}")
