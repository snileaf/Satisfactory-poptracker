import json
import math
import re
from pathlib import Path

LUA_FILE = Path("hard_drive_tracking.lua")
SCIM_FILE = Path("scim_data.json")
MAX_MATCH_DISTANCE = 5000  # Unreal units (100 units = 1 meter)
COORD_TOLERANCE = 0        # Set to e.g. 5 if you want to ignore <=5 unit drift


def normalize_req(req: str) -> str:
    """Normalize requirement text for reliable comparison."""
    req = req.strip().lower()
    req = re.sub(r"^requires\s+", "", req)
    req = re.sub(r"\s+", " ", req)
    # Clean common Unreal class names if SCIM exports raw IDs (e.g. Desc_Motor_C -> motor)
    req = re.sub(r"\bdesc_([a-z0-9_]+)_c\b", lambda m: m.group(1).replace("_", " "), req)
    return req


def parse_lua(path: Path) -> list[dict]:
    """Parse HARD_DRIVE_LOCATION_LOOKUP from hard_drive_tracking.lua."""
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(r'\["(-?\d+),(-?\d+),(-?\d+)"\]\s*=\s*"([^"]+)"')
    entries = []

    for match in pattern.finditer(text):
        x, y, z, value = int(match.group(1)), int(match.group(2)), int(match.group(3)), match.group(4)
        parts = value.split("/")
        label = parts[1] if len(parts) > 1 else value
        req_segment = parts[-1] if parts else ""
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
    """
    Recursively locate drop pod objects inside SCIM's JSON payload.
    Adjust the field names below if SCIM changes its schema.
    """
    pods = []

    def walk(node):
        if isinstance(node, dict):
            # Look for objects that have x/y coordinates and drop-pod/requirement fields
            if "x" in node and "y" in node and any(
                k in node for k in ("power", "item", "powerNeeded", "itemNeeded", "className", "type")
            ):
                # Filter out non-drop-pod markers if this is a combined map file
                node_str = str(node).lower()
                if "droppod" in node_str or "drop_pod" in node_str or "power" in node or "item" in node:
                    pods.append(node)
                    return
            for k, v in node.items():
                if k.lower() in ("drop_pods", "droppods", "hard_drives", "harddrives") and isinstance(v, list):
                    for item in v:
                        if isinstance(item, dict) and "x" in item and "y" in item:
                            pods.append(item)
                    return
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)

    parsed = []
    for p in pods:
        x = round(float(p["x"]))
        y = round(float(p["y"]))

        # Build a normalized requirement string from SCIM fields
        power = p.get("power") or p.get("powerNeeded") or 0
        item = p.get("item") or p.get("itemNeeded") or p.get("requiredItem")
        qty = p.get("quantity") or p.get("amount") or p.get("itemQuantity")

        if isinstance(item, dict):
            qty = qty or item.get("quantity") or item.get("amount")
            item = item.get("name") or item.get("className") or str(item)

        if power and float(power) > 0:
            req_raw = f"{int(float(power))} MW"
        elif item:
            req_raw = f"{int(qty)}x {item}" if qty else str(item)
        else:
            req_raw = "Open"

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

    print(f"Loaded {len(lua_drives)} drives from Lua, {len(scim_drives)} from SCIM.\n")
    if not scim_drives:
        print("No drop pods detected. Inspect the top-level keys of scim_data.json and update extract_scim_pods().")
        return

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