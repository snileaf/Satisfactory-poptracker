import json
import math
import re
from pathlib import Path

LUA_FILE = Path("hard_drive_tracking.lua")
SCIM_FILE = Path("scim_data.json")
MAX_MATCH_DISTANCE = 5000  # Unreal units (100 units = 1 meter)
COORD_TOLERANCE = 0        # Set to e.g. 5 if you want to ignore <=5 unit drift


def js_round(val) -> int:
    """Match JavaScript Math.round() behavior (round half toward +infinity)."""
    return math.floor(float(val) + 0.5)


def biome_sort_key(label: str) -> tuple[str, int, str]:
    """Sort by biome moniker alphabetically, then by numeric ID (e.g. AC #1 -> ('AC', 1))."""
    match = re.search(r"\b([A-Za-z]+)\s*#(\d+)\b", label)
    if match:
        return (match.group(1).upper(), int(match.group(2)), label)
    return ("ZZZ", 0, label)


def normalize_req(req: str) -> str:
    """Normalize requirement text for reliable comparison."""
    req = req.strip().lower()
    req = re.sub(r"^requires\s+", "", req)
    req = re.sub(r"\s+", " ", req)
    req = re.sub(r"\bscrews\b", "screw", req)
    req = re.sub(r"\bdesc_([a-z0-9_]+)_c\b", lambda m: m.group(1).replace("_", " "), req)
    return req


def parse_lua(path: Path) -> list[dict]:
    """Parse HARD_DRIVE_LOCATION_LOOKUP from hard_drive_tracking.lua."""
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(r'\["(-?\d+),(-?\d+),(-?\d+)"\]\s*=\s*"([^"]+)"')
    entries = []

    for match in pattern.finditer(text):
        x, y, z, value = int(match.group(1)), int(match.group(2)), int(match.group(3)), match.group(4)
        # Split at most twice so slashes inside hazards (e.g. Rad/Rad Hog) stay intact
        parts = value.split("/", 2)
        label = parts[1] if len(parts) > 1 else value
        req_segment = parts[2] if len(parts) > 2 else ""
        # Strip trailing hazards like " - Cliff Hog" or " - Gas/Alpha Stinger"
        req_clean = req_segment.split(" - ")[0].strip()

        entries.append({
            "x": x,
            "y": y,
            "z": z,
            "label": label,
            "req_raw": req_clean,
            "req_norm": normalize_req(req_clean),
        })
    return entries


def extract_scim_pods(data) -> list[dict]:
    """Extract drop pods from the exported scim_data.json list."""
    pods = data if isinstance(data, list) else []
    parsed = []

    for p in pods:
        if not isinstance(p, dict) or "x" not in p or "y" not in p:
            continue

        raw_opts = p.get("rawOptions") or {}
        x = js_round(p["x"])
        y = js_round(p["y"])

        power = p.get("power") or raw_opts.get("power") or raw_opts.get("powerNeeded") or 0
        item = raw_opts.get("itemName") or p.get("item") or raw_opts.get("item")
        qty = raw_opts.get("itemQuantity") or p.get("quantity") or raw_opts.get("quantity")

        reqs = []
        if item:
            reqs.append(f"{int(qty)}x {item}" if qty else str(item))
        if power and float(power) > 0:
            reqs.append(f"{int(float(power))} MW")

        req_raw = " + ".join(reqs) if reqs else "Open"

        parsed.append({
            "x": x,
            "y": y,
            "req_raw": req_raw,
            "req_norm": normalize_req(req_raw),
            "raw": p,
        })
    return parsed


def main():
    lua_drives = parse_lua(LUA_FILE)
    scim_json = json.loads(SCIM_FILE.read_text(encoding="utf-8"))
    scim_drives = extract_scim_pods(scim_json)

    print(f"Loaded {len(lua_drives)} drives from Lua, {len(scim_drives)} from SCIM.")
    if not scim_drives:
        print("No drop pods detected. Inspect the top-level keys of scim_data.json and update extract_scim_pods().")
        return

    # Print one sample SCIM pod so we can verify the exact item/power field names
    print("Sample SCIM pod:", json.dumps(scim_drives[0]["raw"]), "\n")

    matched_lua_indices = set()
    coord_diffs = []
    req_diffs = []
    unmatched_scim = []

    for scim in scim_drives:
        best_idx = None
        best_dist = float("inf")

        for idx, lua in enumerate(lua_drives):
            if idx in matched_lua_indices:
                continue
            dist = math.hypot(scim["x"] - lua["x"], scim["y"] - lua["y"])
            if dist < best_dist:
                best_dist = dist
                best_idx = idx

        if best_idx is not None and best_dist <= MAX_MATCH_DISTANCE:
            matched_lua_indices.add(best_idx)
            lua = lua_drives[best_idx]

            dx = scim["x"] - lua["x"]
            dy = scim["y"] - lua["y"]
            if abs(dx) > COORD_TOLERANCE or abs(dy) > COORD_TOLERANCE:
                coord_diffs.append((lua, scim, dx, dy, best_dist))

            if scim["req_norm"] != lua["req_norm"]:
                req_diffs.append((lua, scim))
        else:
            unmatched_scim.append(scim)

    unmatched_lua = [lua for idx, lua in enumerate(lua_drives) if idx not in matched_lua_indices]

    # Sort all Lua-matched results by biome moniker + numeric ID
    coord_diffs.sort(key=lambda item: biome_sort_key(item[0]["label"]))
    req_diffs.sort(key=lambda item: biome_sort_key(item[0]["label"]))
    unmatched_lua.sort(key=lambda lua: biome_sort_key(lua["label"]))

    print(f"=== COORDINATE DISCREPANCIES ({len(coord_diffs)}) ===")
    for lua, scim, dx, dy, dist in coord_diffs:
        print(f"  {lua['label']}")
        print(f"    Lua:  ({lua['x']}, {lua['y']})")
        print(f"    SCIM: ({scim['x']}, {scim['y']})  [dx={dx:+d}, dy={dy:+d}, dist={dist:.1f}]")

    print(f"\n=== REQUIREMENT DISCREPANCIES ({len(req_diffs)}) ===")
    for lua, scim in req_diffs:
        print(f"  {lua['label']}")
        print(f"    Lua:  {lua['req_raw']}")
        print(f"    SCIM: {scim['req_raw']}")

    print(f"\n=== IN SCIM ONLY ({len(unmatched_scim)}) ===")
    for scim in unmatched_scim:
        print(f"  ({scim['x']}, {scim['y']}) -> {scim['req_raw']}")

    print(f"\n=== IN LUA ONLY ({len(unmatched_lua)}) ===")
    for lua in unmatched_lua:
        print(f"  {lua['label']} -> {lua['req_raw']}")


if __name__ == "__main__":
    main()