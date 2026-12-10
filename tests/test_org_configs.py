"""Org configs (config/org.<name>.yaml): every config loads, and native crash
frames resolve to a repo path that carries a component -- a native suspect
with component None can't be routed to an owner."""

import pytest
from pydantic import ValidationError

from app.incidents.frames import resolve_frame_path
from app.orgs import OrgConfig, available_orgs, load_org

ORGS = available_orgs()


def test_demo_is_available() -> None:
    assert "demo" in ORGS


@pytest.mark.parametrize("name", ORGS)
def test_config_loads_under_its_own_name(name: str) -> None:
    assert load_org(name).name == name


@pytest.mark.parametrize("name", ORGS)
def test_every_native_root_is_covered_by_a_component(name: str) -> None:
    org = load_org(name)
    for rule in org.frame_paths.native:
        for ext in rule.extensions:
            assert org.component_for(f"{rule.root}deep/nested/File{ext}") is not None, (rule.platform, ext)


@pytest.mark.parametrize("name", ORGS)
def test_web_frames_never_take_a_native_component(name: str) -> None:
    org = load_org(name)
    native = {org.component_for(f"{rule.root}x{rule.extensions[0]}") for rule in org.frame_paths.native}
    assert org.component_for("src/app/main.ts") not in native


# -------------------------------------------------------------- demo frames

ORG = load_org("demo")

TREE = frozenset({
    "src/app/main.ts",
    "src/modules/push/registration.ts",
    "android/app/src/main/java/io/github/gerrithoskins/meidemo/MainActivity.kt",
    "android/app/src/main/java/io/github/gerrithoskins/meidemo/push/TokenStore.java",
    "ios/App/App/AppDelegate.swift",
    "ios/App/App/Push/PushHandler.m",
})


def component_of(**frame) -> tuple[str | None, str | None]:
    path = resolve_frame_path(ORG.frame_paths, frame, TREE)
    return path, ORG.component_for(path) if path else None


@pytest.mark.parametrize(("frame", "expected"), [
    ({"filename": "MainActivity.kt", "module": "io.github.gerrithoskins.meidemo.MainActivity", "in_app": True},
     ("android/app/src/main/java/io/github/gerrithoskins/meidemo/MainActivity.kt", "android")),
    ({"filename": "TokenStore.java", "module": "io.github.gerrithoskins.meidemo.push.TokenStore$1"},
     ("android/app/src/main/java/io/github/gerrithoskins/meidemo/push/TokenStore.java", "android")),
    ({"filename": "AppDelegate.swift", "abs_path": "/Users/ci/builds/x/ios/App/App/AppDelegate.swift", "in_app": True},
     ("ios/App/App/AppDelegate.swift", "ios")),
    ({"filename": "PushHandler.m", "in_app": True}, ("ios/App/App/Push/PushHandler.m", "ios")),
    ({"abs_path": "capacitor://localhost/src/modules/push/registration.ts"},
     ("src/modules/push/registration.ts", "push")),
    ({"abs_path": "https://localhost/src/app/main.ts"}, ("src/app/main.ts", "app")),
    # Real mei-demo-app@1.5.2 JS frame (Vite source map, Sentry-resolved).
    ({"abs_path": "/../src/modules/push/registration.ts", "filename": "../../src/modules/push/registration.ts",
      "in_app": True}, ("src/modules/push/registration.ts", "push")),
    ({"filename": "../../src/app/main.ts"}, ("src/app/main.ts", "app")),
])
def test_demo_frames_map_to_components(frame: dict, expected: tuple[str, str]) -> None:
    assert component_of(**frame) == expected


@pytest.mark.parametrize("frame", [
    {"filename": "Looper.java", "module": "android.os.Looper", "in_app": False},
    {"filename": "Bridge.java", "module": "com.getcapacitor.Bridge", "in_app": False},
    {"abs_path": "capacitor://localhost/assets/index-BxY3k9aZ.js"},
    {"abs_path": "https://localhost/node_modules/@capacitor/core/dist/index.js"},
    {"abs_path": "/../node_modules/@vue/runtime-core/dist/runtime-core.esm-bundler.js",
     "filename": "../../node_modules/@vue/runtime-core/dist/runtime-core.esm-bundler.js"},
    {"abs_path": "/../src/not/in/tree.ts"},
])
def test_demo_library_and_bundle_frames_stay_unmapped(frame: dict) -> None:
    assert component_of(**frame) == (None, None)


def test_native_root_must_be_a_repo_directory() -> None:
    raw = load_org("demo").model_dump()
    raw["frame_paths"]["native"][0]["root"] = "android"
    with pytest.raises(ValidationError, match="root"):
        OrgConfig.model_validate(raw)
