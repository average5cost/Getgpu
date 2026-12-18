"""AutoDL region_sign registry, Chinese display names, and priority matching."""

from __future__ import annotations

# Ordered by user focus: Neimeng (most 3090s) -> West -> Chongqing -> BeijingA -> BeijingB -> Foshan
REGION_GROUPS: list[tuple[str, tuple[str, ...]]] = [
    ("内蒙B区", ("nm-B1", "nm-B2", "neimeng-A", "neimeng-B", "neimeng-C", "neimeng-D")),
    ("西北B区", ("west-B", "west-C", "west-D", "west-E")),
    ("重庆A区", ("cq-A1", "cq-A2", "chongqing-A")),
    ("北京A区", ("beijing-A", "beijing-B", "beijing-D", "beijing-E")),
    ("北京B区", ("bj-B1", "bj-B2")),
    ("佛山区", ("foshan-A", "fs-A1")),
]

DEFAULT_REGION_SIGNS: list[str] = [
    sign for _, signs in REGION_GROUPS for sign in signs
]

SIGN_TO_NAME: dict[str, str] = {
    sign.lower(): label for label, signs in REGION_GROUPS for sign in signs
}


def region_display_name(region_sign: str, fallback: str = "") -> str:
    if fallback and fallback != region_sign:
        return fallback
    label = SIGN_TO_NAME.get((region_sign or "").strip().lower())
    if label:
        return f"{label} ({region_sign})" if region_sign else label
    return fallback or region_sign


def match_region_priority(
    region_sign: str,
    region_name: str,
    filters: list[str],
) -> int | None:
    """Return index of first matching region filter (smaller = higher priority)."""
    cleaned = [f.strip() for f in filters if f.strip()]
    if not cleaned:
        return 0
    sign_l = (region_sign or "").strip().lower()
    display_l = region_display_name(region_sign, region_name).lower()
    raw_name_l = (region_name or "").strip().lower()

    for idx, raw_f in enumerate(cleaned):
        f_l = raw_f.lower().replace(" ", "")
        if f_l == sign_l or f_l in display_l.replace(" ", "") or f_l in raw_name_l.replace(" ", ""):
            return idx
        # Also match canonical group labels (e.g. "内蒙" matches "内蒙B区" -> nm-B1)
        for label, signs in REGION_GROUPS:
            if f_l in label.lower() and any(s.lower() == sign_l for s in signs):
                return idx
    return None


def resolve_region_signs(
    filters: list[str],
    known_signs: list[str] | None = None,
) -> list[str]:
    """Expand Chinese/English region filters into concrete AutoDL region_sign codes."""
    cleaned = [f.strip() for f in filters if f.strip()]
    if not cleaned:
        return []
    pool = list(known_signs or DEFAULT_REGION_SIGNS)
    for sign in DEFAULT_REGION_SIGNS:
        if sign not in pool:
            pool.append(sign)

    matched: list[str] = []
    for raw_f in cleaned:
        f_l = raw_f.lower().replace(" ", "")
        hit_any = False
        for sign in pool:
            if match_region_priority(sign, "", [raw_f]) is not None:
                if sign not in matched:
                    matched.append(sign)
                hit_any = True
        if not hit_any and raw_f not in matched:
            matched.append(raw_f)
    return matched
