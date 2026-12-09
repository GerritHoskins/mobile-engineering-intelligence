"""Stack frame -> repo path (app.incidents.frames): a path is claimed only when
it exists in the repo tree. Frame shapes follow what Sentry stores for each
platform: Android JVM frames carry a bare `filename` plus the class in
`module`; Apple frames carry a build-machine `abs_path` (or nothing, for
system frames); Capacitor WebView frames carry an origin-prefixed URL."""

import httpx
import pytest
from pydantic import ValidationError

from app.connectors.github import GitHubClient
from app.incidents.context import CommitInfo, IncidentInfo, ReleaseGraph, build_incident_context
from app.incidents.frames import resolve_frame_path
from app.incidents.normalize import normalize_event, normalize_frame, tree_for_release
from app.orgs import FramePathConfig, load_org

ORG = load_org("demo")
RULES = ORG.frame_paths

TREE = frozenset({
    "src/app/main.ts",
    "src/modules/push/registration.ts",
    "android/app/src/main/java/de/mei/app/MainActivity.kt",
    "android/app/src/main/java/de/mei/app/push/PushPlugin.kt",
    "android/app/src/main/java/de/mei/app/push/TokenStore.java",
    # Same file name in two packages: only `module` can tell them apart.
    "android/app/src/main/java/de/mei/app/profile/Mapper.kt",
    "android/app/src/main/java/de/mei/app/search/Mapper.kt",
    # An app file that shares its name with an AndroidX class.
    "android/app/src/main/java/de/mei/app/ui/Fragment.kt",
    "ios/App/App/AppDelegate.swift",
    "ios/App/App/Push/PushHandler.swift",
    "ios/App/App/Profile/Formatter.swift",
    "ios/App/App/Search/Formatter.swift",
})


def resolve(tree=TREE, **frame) -> str | None:
    return resolve_frame_path(RULES, frame, tree)


# ------------------------------------------------------------------ Kotlin / Java


def test_kotlin_frame_maps_through_its_package() -> None:
    assert resolve(filename="MainActivity.kt", module="de.mei.app.MainActivity", in_app=True) == (
        "android/app/src/main/java/de/mei/app/MainActivity.kt")


def test_kotlin_lambda_and_inner_classes_map_to_the_outer_file() -> None:
    assert resolve(filename="PushPlugin.kt", module="de.mei.app.push.PushPlugin$register$1") == (
        "android/app/src/main/java/de/mei/app/push/PushPlugin.kt")


def test_java_frame_maps_through_its_package() -> None:
    assert resolve(filename="TokenStore.java", abs_path="TokenStore.java", module="de.mei.app.push.TokenStore") == (
        "android/app/src/main/java/de/mei/app/push/TokenStore.java")


def test_kotlin_module_disambiguates_same_file_name() -> None:
    assert resolve(filename="Mapper.kt", module="de.mei.app.search.Mapper") == (
        "android/app/src/main/java/de/mei/app/search/Mapper.kt")


def test_ambiguous_bare_kotlin_name_without_module_is_unmappable() -> None:
    assert resolve(filename="Mapper.kt", in_app=True) is None


def test_library_class_never_falls_back_to_an_app_file_of_the_same_name() -> None:
    assert resolve(filename="Fragment.kt", module="androidx.fragment.app.Fragment", in_app=False) is None


def test_capacitor_android_plugin_frame_is_unmappable() -> None:
    assert resolve(filename="PushNotificationsPlugin.java",
                   module="com.capacitorjs.plugins.pushnotifications.PushNotificationsPlugin") is None
    assert resolve(filename="Bridge.java", module="com.getcapacitor.Bridge") is None


def test_android_framework_frame_is_unmappable() -> None:
    assert resolve(filename="Looper.java", module="android.os.Looper") is None


# ------------------------------------------------------------------------ Swift


def test_swift_build_machine_path_is_anchored_at_ios_root() -> None:
    assert resolve(filename="AppDelegate.swift",
                   abs_path="/Users/runner/work/mei-app/mei-app/ios/App/App/AppDelegate.swift") == (
        "ios/App/App/AppDelegate.swift")


def test_swift_anchor_skips_an_ios_directory_outside_the_repo() -> None:
    assert resolve(abs_path="/Users/dev/ios/mei-app/ios/App/App/Push/PushHandler.swift") == (
        "ios/App/App/Push/PushHandler.swift")


def test_swift_bare_name_maps_only_when_unique_and_in_app() -> None:
    assert resolve(filename="PushHandler.swift", in_app=True) == "ios/App/App/Push/PushHandler.swift"
    assert resolve(filename="PushHandler.swift", in_app=False) is None
    assert resolve(filename="Formatter.swift", in_app=True) is None  # two candidates


def test_swift_abs_path_disambiguates_same_file_name() -> None:
    assert resolve(filename="Formatter.swift", abs_path="/tmp/build/ios/App/App/Search/Formatter.swift") == (
        "ios/App/App/Search/Formatter.swift")


def test_swift_file_missing_from_tree_is_unmappable() -> None:
    assert resolve(filename="Deleted.swift", abs_path="/ci/ios/App/App/Deleted.swift", in_app=True) is None


def test_apple_system_frame_without_file_is_unmappable() -> None:
    assert resolve(function="objc_exception_throw", package="libobjc.A.dylib") is None


def test_capacitor_ios_pod_from_node_modules_is_unmappable() -> None:
    # Contains "/ios/" too: node_modules must win before any anchoring.
    assert resolve(filename="CAPBridge.swift", in_app=True,
                   abs_path="/Users/runner/work/mei-app/node_modules/@capacitor/ios/Capacitor/Capacitor/CAPBridge.swift"
                   ) is None


# ------------------------------------------------------------- Capacitor / web


@pytest.mark.parametrize("filename", [
    "app:///src/app/main.ts",
    "capacitor://localhost/src/app/main.ts",
    "http://localhost/src/app/main.ts",
    "webpack:///src/app/main.ts",
])
def test_web_frame_maps_from_every_capacitor_origin(filename: str) -> None:
    assert resolve(filename=filename) == "src/app/main.ts"


@pytest.mark.parametrize("filename", [
    "app:///node_modules/@capacitor/core/dist/index.js",
    "capacitor://localhost/node_modules/@capacitor/push-notifications/dist/esm/web.js",
    "app:///main.3f9a1c.js",
])
def test_dependency_and_bundle_frames_are_unmappable(filename: str) -> None:
    assert resolve(filename=filename, in_app=True) is None


def test_web_path_missing_from_tree_is_unmappable() -> None:
    assert resolve(filename="app:///src/modules/removed.ts") is None


def test_no_tree_maps_nothing() -> None:
    assert resolve(tree=frozenset(), filename="app:///src/app/main.ts") is None


# ----------------------------------------------------------------- config / tree


def test_native_root_must_be_a_repo_directory() -> None:
    with pytest.raises(ValidationError):
        FramePathConfig(native=[{"platform": "ios", "root": "ios", "extensions": [".swift"]}])
    with pytest.raises(ValidationError):
        FramePathConfig(native=[{"platform": "ios", "root": "/ios/", "extensions": [".swift"]}])


def test_untagged_release_resolves_against_all_known_files() -> None:
    trees = {"mei-demo-app@1.0.0": frozenset({"a.ts"}), "mei-demo-app@1.1.0": frozenset({"b.ts"})}
    assert tree_for_release(trees, "mei-demo-app@1.1.0") == {"b.ts"}
    assert tree_for_release(trees, "mei-demo-app@1.1.1") == {"a.ts", "b.ts"}
    assert tree_for_release({}, None) == frozenset()


def test_normalize_event_uses_the_tree_of_the_event_release() -> None:
    event = {
        "eventID": "e1", "groupID": "1", "dateCreated": "2026-12-01T10:00:00Z",
        "tags": [{"key": "release", "value": "mei-demo-app@1.1.0"}],
        "entries": [{"type": "exception", "data": {"values": [{"type": "X", "value": "y", "stacktrace": {"frames": [
            {"filename": "app:///src/app/main.ts", "lineNo": 1, "inApp": True},
        ]}}]}}],
    }
    with_file = normalize_event(ORG, event, {"mei-demo-app@1.1.0": frozenset({"src/app/main.ts"}),
                                             "mei-demo-app@1.0.0": frozenset()})
    without = normalize_event(ORG, event, {"mei-demo-app@1.1.0": frozenset(),
                                           "mei-demo-app@1.0.0": frozenset({"src/app/main.ts"})})
    assert [f["path"] for f in with_file["frames"]] == ["src/app/main.ts"]
    assert [f["path"] for f in without["frames"]] == [None]


def _github(tree_payload: dict) -> GitHubClient:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/o/r/git/trees/v1.0.0"
        assert request.url.params["recursive"] == "1"
        return httpx.Response(200, json=tree_payload)

    return GitHubClient("o/r", "t", transport=httpx.MockTransport(handler))


def test_tree_listing_keeps_blobs_only() -> None:
    github = _github({"truncated": False, "tree": [
        {"path": "ios", "type": "tree"}, {"path": "ios/App/App/AppDelegate.swift", "type": "blob"},
        {"path": "android/vendor-sdk", "type": "commit"},  # submodule
    ]})
    assert github.list_tree_paths("v1.0.0") == ["ios/App/App/AppDelegate.swift"]


def test_truncated_tree_fails_loudly() -> None:
    github = _github({"truncated": True, "tree": [{"path": "a.ts", "type": "blob"}]})
    with pytest.raises(RuntimeError, match="truncated"):
        github.list_tree_paths("v1.0.0")


# ------------------------------------------------------- end to end: the finding


def _context(frames: list[dict], changed: tuple[str, ...]) -> dict:
    tree = TREE
    incident = IncidentInfo(
        sentry_issue_id="N1", title="crash", culprit=None, first_release="mei-demo-app@1.1.0",
        first_release_version="1.1.0", frames=tuple(normalize_frame(ORG, f, tree) for f in frames),
    )
    commit = CommitInfo("sha-1", "MEI-1: change", tuple((p, ORG.component_for(p)) for p in changed), ("MEI-1",))
    graph = ReleaseGraph(tagged_versions=("1.0.0", "1.1.0"), commits={"1.1.0": (commit,)})
    return build_incident_context(incident, graph).model_dump()


ANDROID_LIBRARY_CRASH = [
    {"filename": "Looper.java", "module": "android.os.Looper", "in_app": False},
    {"filename": "Bridge.java", "module": "com.getcapacitor.Bridge", "in_app": False},
    {"filename": "PushNotificationsPlugin.java",
     "module": "com.capacitorjs.plugins.pushnotifications.PushNotificationsPlugin", "in_app": False},
]


def test_crash_only_in_platform_and_plugin_code_is_frames_unmappable() -> None:
    """The bug: these frames used to become repo paths (`Looper.java`, ...),
    so the context said NO_SUSPECT_COMMIT -- 'we looked, nothing changed' --
    when it never had a repo path to look for."""
    context = _context(ANDROID_LIBRARY_CRASH, changed=("src/app/main.ts",))
    assert context["suspects"] == "UNKNOWN"
    assert [f["code"] for f in context["findings"]] == ["FRAMES_UNMAPPABLE"]


def test_kotlin_crash_in_changed_file_names_the_suspect() -> None:
    frames = [*ANDROID_LIBRARY_CRASH,
              {"filename": "PushPlugin.kt", "module": "de.mei.app.push.PushPlugin$register$1", "lineno": 88,
               "function": "invoke", "in_app": True}]
    context = _context(frames, changed=("android/app/src/main/java/de/mei/app/push/PushPlugin.kt",))
    (suspect,) = context["suspects"]
    assert suspect["evidence_frames"] == [
        {"path": "android/app/src/main/java/de/mei/app/push/PushPlugin.kt", "function": "invoke", "lineno": 88}]


def test_swift_crash_in_unchanged_file_is_no_suspect_commit() -> None:
    frames = [{"filename": "AppDelegate.swift", "abs_path": "/Users/ci/w/ios/App/App/AppDelegate.swift",
               "in_app": True}]
    context = _context(frames, changed=("src/app/main.ts",))
    assert context["suspects"] == []
    assert [f["code"] for f in context["findings"]] == ["NO_SUSPECT_COMMIT"]
