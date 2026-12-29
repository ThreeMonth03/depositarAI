"""Build synthetic resources and compile the pinned parser."""

import csv
import io
import os
import shlex
import shutil
import subprocess
import unittest
import zlib
from pathlib import Path

from depositarai.operations import dockerfile
from depositarai.operations.documents import extractor
from depositarai.operations.shared.paths import repository_root
from depositarai.serialization import strict_json

ROOT = repository_root()
SOURCE = ROOT / "deploy/docker/extractor"
JARS = Path("/opt/depositarai-extractor/lib")  # In the CI image


def _stream(payload):
    return (
        f"<< /Length {len(payload)} >>\nstream\n".encode("ascii")
        + payload
        + b"\nendstream"
    )


def _document(objects):
    document = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, payload in enumerate(objects, 1):
        offsets.append(len(document))
        document.extend(f"{number} 0 obj\n".encode("ascii"))
        document.extend(payload)
        document.extend(b"\nendobj\n")
    xref = len(document)
    document.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    document.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        document.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    document.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(document)


def pdf_fixture(text):
    """Return deterministic bytes whose printable glyph 0x42 maps to NUL.

    Other Unicode characters use distinct printable glyph codes and UTF-16BE
    ToUnicode values. At most 93 distinct non-NUL characters are supported.
    This encodes a syntactic mapping; PDFBox/Fess may still transform output.
    """
    if type(text) is not str or not text:
        raise ValueError("fixture text must be a non-empty exact str")
    characters = tuple(dict.fromkeys(text.replace("\x00", "")))
    available = [code for code in range(0x21, 0x7F) if code != 0x42]
    if len(characters) > len(available):
        raise ValueError("fixture supports 93 distinct non-NUL characters")
    glyphs = dict(zip(characters, available))
    glyphs["\x00"] = 0x42
    mappings = "\n".join(
        f"<{code:02X}> <{character.encode('utf-16-be').hex().upper()}>"
        for character, code in glyphs.items()
    )
    cmap = (
        "/CIDInit /ProcSet findresource begin\n"
        "12 dict begin\nbegincmap\n"
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) "
        "/Supplement 0 >> def\n"
        "/CMapName /FixtureUnicode def\n/CMapType 2 def\n"
        "1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
        f"{len(glyphs)} beginbfchar\n{mappings}\nendbfchar\n"
        "endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend"
    ).encode("ascii")
    encoded = bytes(glyphs[character] for character in text).hex().upper()
    content = f"BT\n/F1 12 Tf\n20 70 Td\n<{encoded}> Tj\nET".encode("ascii")
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 100] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
        b"/Encoding /WinAnsiEncoding /ToUnicode 6 0 R >>",
        _stream(content),
        _stream(cmap),
    )
    return _document(objects)


def packed(part, copies, first=b"", last=b""):
    """Return a small stream that unpacks to very many copies of a part."""
    packer = zlib.compressobj()
    data = packer.compress(first)
    data += b"".join(packer.compress(part) for _ in range(copies))
    data += packer.compress(last) + packer.flush()
    return (
        b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(data)
        + data
        + b"\nendstream"
    )


def text_pdf(*pages):
    """Return a PDF with these streams as pages and a font for them."""
    kids = b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(pages)),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, page in enumerate(pages):
        objects += (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] "
            b"/Resources << /Font << /F1 3 0 R >> >> "
            b"/Contents %d 0 R >>" % (5 + 2 * i),
            page,
        )
    return _document(objects)


TITLE = b"BT /F1 9 Tf 5 90 Td (Opening words) Tj ET\n"


def scan_of(size):
    """Return a PDF of exactly this size with a title and one picture."""

    def document(length):
        return _document(
            (
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] "
                b"/Resources << /Font << /F1 4 0 R >> "
                b"/XObject << /Im 5 0 R >> >> /Contents 6 0 R >>",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 "
                b"/ColorSpace /DeviceGray /BitsPerComponent 8 "
                b"/Filter /DCTDecode /Length %d >>\nstream\n"
                % length
                + bytes(length)
                + b"\nendstream",
                _stream(b"BT /F1 9 Tf (Title) Tj ET q /Im Do Q"),
            )
        )

    length = size - 2000
    return document(length + size - len(document(length)))


def csv_fixture(columns, values, encoding="utf-8"):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(columns)
    writer.writerow(values)
    text = stream.getvalue()
    if encoding == "utf-16":
        return b"\xff\xfe" + text.encode("utf-16-le")
    return text.encode(encoding)


def identity(image_id):
    return {
        "image_id": image_id,
        "source_sha256": extractor.source_identity(ROOT),
        "base_image": extractor.BASE_IMAGE,
    }


def image():
    # CI passes the ID of the image that the same job scans.
    image_id = os.environ.get("DEPOSITAR_TEST_EXTRACTOR_IMAGE")
    return (
        extractor.build_image(ROOT) if image_id is None else identity(image_id)
    )


def compile_parser(directory, source=SOURCE):
    javac = shutil.which("javac")
    if not javac:
        reason = "The extractor tests need javac from the CI image."
        if os.getenv("CI") or os.getenv("CI_ENV"):
            raise AssertionError(reason)
        raise unittest.SkipTest(reason)

    instructions = list(
        dockerfile.instructions((SOURCE / "Dockerfile").read_text())
    )
    (compile_step,) = (
        row
        for row in instructions
        if row.command == "RUN" and "javac " in row.arguments
    )
    arguments = shlex.split(compile_step.arguments)
    release = arguments[arguments.index("--release") + 1]
    version = subprocess.check_output([javac, "-version"], text=True)
    if version.split()[1].split(".")[0] != release:
        raise AssertionError(f"The extractor needs JDK {release}.")
    classes = directory / "classes"
    classes.mkdir()
    subprocess.run(
        [
            javac,
            *(
                word.replace("/lib-jars/", f"{JARS}/")
                .replace("/classes", str(classes))
                .replace("/source/", f"{source}/")
                for word in arguments[arguments.index("javac") + 1 :]
            ),
        ],
        check=True,
    )
    return parser_command(instructions, javac, classes)


def parser_command(instructions, javac, classes):
    (entrypoint,) = (
        strict_json(row.arguments.encode())
        for row in instructions
        if row.command == "ENTRYPOINT"
    )
    java = str(Path(javac).with_name("java"))
    return [
        word.replace("=/tmp", f"={classes.parent}")
        .replace("/opt/java/openjdk/bin/java", java)
        .replace(f"{JARS.parent}/classes", str(classes))
        .replace(f"{JARS.parent}/log4j2.xml", f"{SOURCE}/log4j2.xml")
        for word in entrypoint
    ]
