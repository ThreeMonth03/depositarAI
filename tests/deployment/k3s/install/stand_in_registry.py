"""Let a branch use the images of its base, which a file names.

Only two functions change, so the module keeps its imports, errors and command.
The model check and the release both need the base's reference, even if the
branch changed the recipe.
"""

from pathlib import Path

path = Path("src/depositarai/operations/image_registry.py")
source = path.read_text()
start = source.index("def published(")
end = source.index("def release_images(")
stub = """def published(name: str, recipe: str, *, login: str | None = None):
    return reference(name, recipe, "").split("@")[1]


def reference(name: str, recipe: str, digest: str):
    images = json.loads((Path.home() / "images.json").read_bytes())
    return images["images"][name]


"""
path.write_text(source[:start] + stub + source[end:])
