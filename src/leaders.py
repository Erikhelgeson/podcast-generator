"""Resolve the current officeholder instead of repeating names from old profiles."""

import json
import re
import urllib.request
from datetime import date
from http.client import HTTPException


def _entity(item):
    if not re.fullmatch(r"Q[0-9]+", item):
        raise ValueError("invalid item ID")
    request = urllib.request.Request(
        f"https://www.wikidata.org/wiki/Special:EntityData/{item}.json",
        headers={"User-Agent": "DailyPodcast/1.0 (personal news briefing)"},
    )
    with urllib.request.urlopen(request, timeout=8) as response:
        return json.load(response)["entities"][item]


def _incumbent(claims, day):
    # Wikidata P580 = term start, P582 = term end. Avoid former officeholders,
    # future appointments and ambiguous transitions, even if marked preferred.
    candidates = set()
    for claim in claims:
        dates = claim.get("qualifiers", {})
        if claim["rank"] == "deprecated" or "P582" in dates:
            continue
        starts = dates.get("P580", [])
        if starts:
            start = starts[0]["datavalue"]["value"]["time"][1:11]
            if date.fromisoformat(start) > day:
                continue
        elif claim["rank"] != "preferred":
            continue
        candidates.add((claim["rank"], claim["mainsnak"]["datavalue"]["value"]["id"]))
    preferred = {item for rank, item in candidates if rank == "preferred"}
    ids = preferred or {item for _, item in candidates}
    return next(iter(ids)) if len(ids) == 1 else None


def current_leader(country, day):
    if country["name"] == "Switzerland":
        return "the Swiss Federal Council"
    try:
        # P35 = head of state, P6 = head of government.
        office = country["office"]
        prop = "P35" if office == "President" else "P6"
        claims = _entity(country["wikidata"])["claims"][prop]
        item = _incumbent(claims, day)
        if item:
            name = _entity(item)["labels"]["en"]["value"].strip()
            if name and "\n" not in name:
                return f"{office} {name}"
    except (OSError, HTTPException, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        print(f"Leader lookup failed ({type(exc).__name__}).")
    print("No unambiguous leader found. Skipping the name today.")
    return None
