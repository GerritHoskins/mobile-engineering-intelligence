"""Stack frame -> repo path.

A frame is claimed only when the path it maps to exists in the repo tree at
the event's release. Anything else -- a minified bundle, a dependency under
node_modules, a platform or library frame, an ambiguous file name -- is
unmappable (None), so the incident context reports FRAMES_UNMAPPABLE instead
of searching commits for a path the repo never had (NO_SUSPECT_COMMIT).

Rules, first match wins:
1. Unmappable patterns (org config) on the raw or prefix-stripped path: None.
2. The prefix-stripped path itself is in the tree (web layer, source-mapped:
   `app:///src/app/main.ts` -> `src/app/main.ts`; Vite's bundle-relative
   `/../src/app/main.ts` -> `src/app/main.ts`).
3. Native frames, by file extension (org config `frame_paths.native`):
   a. a path that contains the platform root, e.g. a build machine's
      `/Users/ci/work/app/ios/App/App/AppDelegate.swift` -> `ios/App/App/AppDelegate.swift`;
   b. JVM frames with a `module` (the class): the file must sit in the
      class's package directory under the root. A module that matches no
      such file is a library or generated class: no fallback to the name;
   c. otherwise an in-app frame's bare file name, if exactly one file under
      the root has that name.
"""

import re
from collections.abc import Set as AbstractSet
from pathlib import PurePosixPath

from app.orgs import FramePathConfig, NativeFrameRule


def _strip(rules: FramePathConfig, raw: str) -> str:
    for prefix in rules.strip_prefixes:
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
            break
    # Vite source maps list sources relative to the bundle (`../../src/x.ts`),
    # and Sentry reports them as `/../src/x.ts` or `../../src/x.ts`. A leading
    # `..` can't climb out of the repo, so drop it; the tree check still decides.
    path = raw.lstrip("/")
    while path.startswith("../"):
        path = path[3:].lstrip("/")
    return path


def _native_rule(rules: FramePathConfig, name: str) -> NativeFrameRule | None:
    for rule in rules.native:
        if name.endswith(rule.extensions):
            return rule
    return None


def _under_root(tree: AbstractSet[str], root: str, suffix: str) -> list[str]:
    return [p for p in tree if p.startswith(root) and p.endswith("/" + suffix)]


def resolve_frame_path(rules: FramePathConfig, frame: dict, tree: AbstractSet[str]) -> str | None:
    """Repo-relative path of `frame` (a raw Sentry frame), or None when it
    can't be resolved in `tree` (the file paths at the event's release)."""
    raws = list(dict.fromkeys(
        r for r in (frame.get("absPath") or frame.get("abs_path"), frame.get("filename")) if r
    ))
    if not raws or not tree:
        return None
    candidates = [_strip(rules, r) for r in raws]
    if any(re.search(pattern, path) for pattern in rules.unmappable for path in raws + candidates):
        return None

    for path in candidates:
        if path in tree:
            return path

    name = PurePosixPath(candidates[-1]).name
    rule = _native_rule(rules, name)
    if rule is None:
        return None

    for path in candidates:
        anchored = "/" + path
        start = anchored.find("/" + rule.root)
        while start != -1:
            if (hit := anchored[start + 1:]) in tree:
                return hit
            start = anchored.find("/" + rule.root, start + 1)

    module = frame.get("module")
    if module and "." in module:
        package = module.split("$", 1)[0].rsplit(".", 1)[0]
        matches = _under_root(tree, rule.root, f"{package.replace('.', '/')}/{name}")
        return matches[0] if len(matches) == 1 else None

    if frame.get("inApp", frame.get("in_app")):
        matches = _under_root(tree, rule.root, name)
        if len(matches) == 1:
            return matches[0]
    return None
