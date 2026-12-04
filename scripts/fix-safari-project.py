"""Configure converter-generated Safari identifiers and build settings.

Xcode 27.2's converter writes the project as `project.xcproj`, a JSON file; older
ones write the text `project.pbxproj`. Both formats need the same fixes, so this
reads whichever the converter produced.
"""
import json
import pathlib
import re
import sys

project, bundle_id = pathlib.Path(sys.argv[1]), sys.argv[2]
if not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", bundle_id):
    raise SystemExit("Invalid Safari bundle identifier")

manifest = next(project.glob("* Extension/Resources/manifest.json"))
version = json.loads(manifest.read_text())["version"]
if not re.fullmatch(r"\d+\.\d+\.\d+", version):
    raise SystemExit(f"Unsupported Safari version: {version}")

xcodeproj = next(project.glob("*.xcodeproj"), None)
if xcodeproj is None:
    raise SystemExit(f"No Xcode project in {project}")
json_project = xcodeproj / "project.xcproj"
pbxproj = xcodeproj / "project.pbxproj"
if not json_project.exists() and not pbxproj.exists():
    raise SystemExit(f"No project file in {xcodeproj}")


def remap_all(original_ids):
    """Map each converter identifier onto the pinned bundle identifier pair.

    Xcode 27's converter can rewrite the containing app identifier independently
    of the extension: with --bundle-identifier app.readfrog.safari.local it emits
    app.readfrog.safari.Read-Frog-Safari for the app but keeps
    app.readfrog.safari.local.Extension. Anchor on the extension identifier,
    which the converter does respect, and derive the app identifier from it.
    """
    if not original_ids:
        raise SystemExit("No PRODUCT_BUNDLE_IDENTIFIER settings found in the converter project")

    extension_ids = [candidate for candidate in original_ids if candidate.endswith(".Extension")]
    extension_id = extension_ids[0] if extension_ids else None
    remaining = [candidate for candidate in original_ids if candidate not in extension_ids]

    prefixes = [
        candidate
        for candidate in remaining
        if extension_id and extension_id.startswith(f"{candidate}.")
    ]
    app_id = max(prefixes, key=len) if prefixes else min(remaining, key=len)

    def remap(old: str) -> str:
        if extension_id and old == extension_id:
            return f"{bundle_id}.Extension"
        if old == app_id:
            return bundle_id
        if extension_id and old.startswith(f"{extension_id}."):
            return f"{bundle_id}.Extension{old[len(extension_id):]}"
        if old.startswith(f"{app_id}."):
            return f"{bundle_id}{old[len(app_id):]}"
        return f"{bundle_id}.{old.rsplit('.', 1)[-1]}"

    mapping = {old: remap(old) for old in original_ids}
    duplicates = {value for value in mapping.values() if list(mapping.values()).count(value) > 1}
    if duplicates:
        raise SystemExit(f"Bundle identifier rewrite collides: {sorted(duplicates)} ({mapping})")
    return mapping


def check_pair(assigned, original_ids, mapping):
    if bundle_id not in assigned or f"{bundle_id}.Extension" not in assigned:
        raise SystemExit(
            f"Converter did not produce the expected app + extension pair: {sorted(assigned)} "
            f"(from {original_ids}, mapped {mapping})"
        )


def strip_trailing_commas(text):
    """Turn the JSON5 Xcode writes into JSON: commas before a closing bracket go."""
    out = []
    in_string = False
    escaped = False
    index = 0
    while index < len(text):
        char = text[index]
        if in_string:
            out.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        if char == ",":
            following = index + 1
            while following < len(text) and text[following] in " \t\r\n":
                following += 1
            if following < len(text) and text[following] in "]}":
                index += 1
                continue
        out.append(char)
        index += 1
    return "".join(out)


if json_project.exists():
    document = json.loads(strip_trailing_commas(json_project.read_text()))
    targets = document.get("targets", [])
    settings = [target.setdefault("build-settings", {}) for target in targets]
    original_ids = sorted(
        {
            target_settings["PRODUCT_BUNDLE_IDENTIFIER"]
            for target_settings in settings
            if "PRODUCT_BUNDLE_IDENTIFIER" in target_settings
        }
    )
    mapping = remap_all(original_ids)
    for target_settings in settings:
        old = target_settings.get("PRODUCT_BUNDLE_IDENTIFIER")
        if old is not None:
            target_settings["PRODUCT_BUNDLE_IDENTIFIER"] = mapping[old]
        # The sandboxed extension talks to the API as well.
        target_settings["ENABLE_OUTGOING_NETWORK_CONNECTIONS"] = "YES"
        target_settings["MARKETING_VERSION"] = version
    assigned = {
        target_settings["PRODUCT_BUNDLE_IDENTIFIER"]
        for target_settings in settings
        if "PRODUCT_BUNDLE_IDENTIFIER" in target_settings
    }
    check_pair(assigned, original_ids, mapping)
    json_project.write_text(json.dumps(document, indent=2) + "\n")
    print(f"Bundle identifiers: {mapping} ({len(assigned)} settings, project.xcproj)")
else:
    text = pbxproj.read_text()
    original_ids = sorted(set(re.findall(r'PRODUCT_BUNDLE_IDENTIFIER = "?([^";]+)"?;', text)))
    mapping = remap_all(original_ids)

    def substitute(match):
        return f'PRODUCT_BUNDLE_IDENTIFIER = "{mapping[match.group(1).strip(chr(34))]}";'

    text, count = re.subn(r"PRODUCT_BUNDLE_IDENTIFIER = ([^;]+);", substitute, text)
    assigned = set(re.findall(r'PRODUCT_BUNDLE_IDENTIFIER = "([^"]+)";', text))
    check_pair(assigned, original_ids, mapping)
    print(f"Bundle identifiers: {mapping} ({count} settings, project.pbxproj)")

    text = re.sub(r"MARKETING_VERSION = [^;]+;", f"MARKETING_VERSION = {version};", text)
    text = re.sub(r"\s*ENABLE_OUTGOING_NETWORK_CONNECTIONS = YES;", "", text)
    text = text.replace(
        "ENABLE_APP_SANDBOX = YES;",
        "ENABLE_APP_SANDBOX = YES;\n\t\t\t\tENABLE_OUTGOING_NETWORK_CONNECTIONS = YES;",
    )
    pbxproj.write_text(text)
