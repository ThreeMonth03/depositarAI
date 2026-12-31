"""Check which files each sealed image can receive, and its base stages."""

import re

import pytest

from depositarai.operations import dockerfile, image_recipes
from scripts.ci.images import runtime_imports

WEB = image_recipes.images()["web"]["dockerfile"]


def _track(monkeypatch, *added):
    tracked = [*image_recipes.tracked_files(), *added]
    monkeypatch.setattr(image_recipes, "tracked_files", lambda: tracked)


@pytest.mark.parametrize(
    "raw",
    (
        b"!web/index.html\n",
        b"**\n",
        b"**\n!web/index.html\n!web/index.html\n",
        "**\n!web/\u9801.html\n".encode(),
        *(
            b"**\n" + rule + b"\n"
            for rule in (
                b"!*",
                b"!*.py",
                b"!web/*",
                b"!web/**",
                b"!web/**/*.ts",
                b"!web/*/main.ts",
                b"!web/ma*.ts",
                b"!web/src/",
                b"!web/src/?.ts",
                b"!web/../out",
                b"!web/..",
                b"!../out.ts",
                b"!web//secret",
                b"!/web/index.html",
                b"! web/index.html",
                b"!!web/index.html",
                b"!**/test_*.py",
                b"**/*.py",
                b"**/index.html",
                b"web/**/test_*.py",
            )
        ),
    ),
)
def test_broad_or_ambiguous_context_rules_are_rejected(raw):
    with pytest.raises(
        image_recipes.ImageRecipeError, match="inventory_invalid"
    ):
        image_recipes._context_rules(raw)


@pytest.mark.parametrize(
    ("rules", "expected"),
    (
        ("!a/*.py", {"a/one.py", "a/two.py", "a/test_one.py"}),
        ("!a/*.py\na/two.py", {"a/one.py", "a/test_one.py"}),
        ("a/two.py\n!a/*.py", {"a/one.py", "a/two.py", "a/test_one.py"}),
        (
            "!a/*.py\n!a/b/*.py\n**/test_*.py",
            {"a/one.py", "a/two.py", "a/b/three.py"},
        ),
        (
            "!a/*.py\n**/test_*.py\n!a/test_one.py",
            {"a/one.py", "a/two.py", "a/test_one.py"},
        ),
        ("!LICENSE\n!a/two.py", {"LICENSE", "a/two.py"}),
    ),
)
def test_the_last_matching_context_rule_decides(rules, expected):
    tracked = (
        *("a/one.py", "a/two.py", "a/b/three.py", "a/note.md"),
        *("a/test_one.py", "a/b/test_three.py", "LICENSE"),
    )
    parsed = image_recipes._context_rules(f"**\n{rules}\n".encode())
    assert image_recipes._context_files(parsed, tracked) == expected


def test_a_context_rule_that_admits_nothing_fails():
    with pytest.raises(
        image_recipes.ImageRecipeError, match="copy_closure_incomplete"
    ):
        image_recipes._context_files([(True, "gone/*.py")], ("a/one.py",))


def test_unlisted_and_test_files_stay_out_of_every_image(monkeypatch):
    recipes = image_recipes.reviewed_recipes()
    test_files = [
        pattern.rpartition("/")[0] + "/" + name
        for recipe in recipes.values()
        for pattern in recipe["patterns"]
        for name in ("test_new.py", "page.test.ts", "page.spec.tsx")
    ]
    assert "src/depositarai/website_backend/test_new.py" in test_files
    _track(
        monkeypatch,
        ".env.private",
        "src/depositarai/api/README.md",
        "src/depositarai/api/new_package/module.py",
        "src/depositarai/catalog/build/new.py",
        "src/depositarai/evaluation/new.py",
        "src/depositarai/operations/new.py",
        "src/depositarai/operations/shared/new.py",
        "scripts/ci/new.py",
        "web/public/private.txt",
        "web/src/new_package/page.ts",
        *test_files,
    )
    assert image_recipes.reviewed_recipes() == recipes


def test_a_new_module_reaches_only_the_images_of_its_package(monkeypatch):
    cases = {
        "src/depositarai/api/conversation/new.py": {"conversation-api"},
        "src/depositarai/catalog/region_data/features.tsv": {
            "conversation-api"
        },
        "src/depositarai/http_server/new.py": {"conversation-api", "web"},
        "src/depositarai/reranker/new.py": {"reranker"},
        "src/depositarai/website_backend/new.py": {"web"},
        "web/src/search/new.ts": {"web-nginx"},
        "web/src/styles/composer.css": {"web-nginx"},
    }
    _track(monkeypatch, *cases)
    recipes = image_recipes.reviewed_recipes()
    assert cases == {
        path: {
            name
            for name, recipe in recipes.items()
            if path in recipe["inputs"]
        }
        for path in cases
    }


def test_no_image_ships_a_test_file():
    test_name = re.compile(
        r"(?:^|/)(?:tests?|__tests__|fixtures)/|(?:^|/)(?:test_|conftest)"
        r"|\.(?:test|spec)\."
    )
    for recipe in image_recipes.reviewed_recipes().values():
        assert not list(filter(test_name.search, recipe["inputs"]))


def test_the_web_nginx_context_has_every_website_source():
    test_file = re.compile(r"/(?:tests?|__tests__)/|\.(?:test|spec)\.")
    sources = {
        path
        for path in image_recipes.tracked_files()
        if path.startswith("web/src/")
        and path.endswith((".ts", ".tsx", ".css", ".txt"))
        and not test_file.search(path)
    }
    assert sources
    assert sources <= image_recipes.reviewed_recipes()["web-nginx"]["inputs"]


def test_each_image_with_places_names_their_sources():
    images = set()
    for name, recipe in image_recipes.reviewed_recipes().items():
        folders = {path.rpartition("/")[0] for path in recipe["inputs"]}
        places = {
            f"{folder}/README.md"
            for folder in folders
            if folder.endswith(("/geo_data", "/region_data"))
        }
        assert places <= recipe["inputs"], name
        if places:
            images.add(name)
    assert images == {"conversation-api", "web"}


def test_each_image_has_the_modules_that_its_import_check_loads():
    recipes = image_recipes.reviewed_recipes()
    images = {"conversation": "conversation-api"}
    for role, modules in runtime_imports.ROLES.items():
        paths = {f"src/{module.replace('.', '/')}.py" for module in modules}
        assert paths <= recipes[images.get(role, role)]["inputs"]


def test_the_reranker_gets_no_source_of_the_other_services():
    # A change to one of these files would restart the reranker on its GPU.
    inputs = image_recipes.reviewed_recipes()["reranker"]["inputs"]
    assert "src/depositarai/serialization.py" in inputs
    assert "src/depositarai/catalog/formats.py" not in inputs
    assert not [
        path
        for path in inputs
        if path.startswith(
            (
                "src/depositarai/api/",
                "src/depositarai/website_backend/",
                "src/depositarai/operations/",
                "src/depositarai/transport/",
            )
        )
    ]


@pytest.fixture
def changed_web(tmp_path, monkeypatch):
    """Resolve only the web recipe, with an edited copy of its Dockerfile."""
    root = dockerfile.ROOT
    _track(monkeypatch)
    web = {"web": image_recipes.images()["web"]}
    monkeypatch.setattr(image_recipes, "images", lambda: web)
    for path in (WEB, WEB + ".dockerignore"):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((root / path).read_bytes())
    monkeypatch.setattr(dockerfile, "ROOT", tmp_path)

    def resolve(edit):
        file = tmp_path / WEB
        file.write_text(edit(file.read_text()))
        return image_recipes.reviewed_recipes()

    return resolve


@pytest.mark.parametrize(
    ("line", "message"),
    (
        ('COPY ["missing.txt", "/tmp/"]', "recipe_unreviewed"),
        ("ADD missing.txt /tmp/", "recipe_unreviewed"),
        ("COPY --from=busybox /bin/sh /tmp/", "recipe_unreviewed"),
        (
            "RUN --mount=from=missing-stage,target=/input true",
            "recipe_unreviewed",
        ),
        (
            "RUN --mount=type=bind,target=/input,from=example.test/input:v1"
            " true",
            "recipe_unreviewed",
        ),
        (
            "RUN --mount=target=/context \\\n"
            " --mount='\"FROM=missing-stage\",target=/input' true",
            "recipe_unreviewed",
        ),
        ("FROM ${UNREVIEWED} AS stray-base", "recipe_unreviewed"),
        (
            f"FROM published:tag@sha256:{'a' * 64} AS stray-base",
            "recipe_bases_changed",
        ),
    ),
)
def test_undeclared_sources_and_bases_are_refused(changed_web, line, message):
    with pytest.raises(image_recipes.ImageRecipeError, match=message):
        changed_web(lambda source: f"{source}\n{line}\n")


@pytest.mark.parametrize(
    "line",
    (
        "RUN --mount='from=uv,\"target=/build input\"' true",
        "FROM scratch AS stray",
    ),
)
def test_declared_stages_are_accepted(changed_web, line):
    assert changed_web(lambda source: f"{source}\n{line}\n")


def test_a_base_can_change_its_digest_but_not_its_repository(changed_web):
    pin = dockerfile.base(WEB, "web-python-base")
    image, _, _ = pin.partition("@")
    digest = image + "@sha256:" + "0" * 64
    assert changed_web(lambda source: source.replace(pin, digest))
    with pytest.raises(
        image_recipes.ImageRecipeError, match="recipe_bases_changed"
    ):
        changed_web(
            lambda source: source.replace(
                digest, "fixture" + digest[digest.index(":") :]
            )
        )


def test_word_files_reach_their_readers(monkeypatch):
    root = "src/depositarai/words/"
    _track(monkeypatch, root + "ja/format.toml", root + "ja/month.toml")
    words = {
        path for path in image_recipes.tracked_files() if path.startswith(root)
    }
    recipes = image_recipes.reviewed_recipes()
    assert words <= recipes["conversation-api"]["inputs"], (
        "deploy/docker/api/Dockerfile.dockerignore"
    )
    assert words & recipes["web"]["inputs"] == {
        path
        for path in words
        if path.rsplit("/", 1)[1]
        in {
            "file_access.toml",
            "format.toml",
            "licence.toml",
            "territories.txt",
        }
    }, "deploy/docker/web/Dockerfile.dockerignore"
