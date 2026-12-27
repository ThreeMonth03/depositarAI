"""Play a CKAN site and two language models for a real installation.

  python -m tests.deployment.k3s.install.stand_ins FOLDER ADDRESS

FOLDER has a certificate for the CKAN site, and ADDRESS is one of this machine
that the Pods reach too. The datasets are invented, in the format of CKAN. Once
FOLDER has a file `next-day`, one of them is about something else.
"""

import json
import re
import ssl
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from tests.api.shared.test_model_service import handler_for, refusal
from tests.operations.shared.test_check_models import Model, said

KEY = "invented-key-of-a-stand-in"
MODEL_PORT = 8081
SUBJECTS = {
    "路燈用電量": "各里路燈每個月的用電度數與燈具型式",
    "紫斑蝶數量": "志工在步道旁記錄的紫斑蝶隻數",
    "鐵路噪音": "鐵路沿線測站每小時的噪音分貝",
    "螢火蟲棲地": "螢火蟲調查樣點與棲地環境描述",
    "公園樹木": "公園內每棵樹的樹種、樹高與胸徑",
    "河川水質": "河川測站的溶氧量、酸鹼值與濁度",
}
YEARS = range(2016, 2024)
CHANGED = "海龜目擊", "潛水員在海灣看到的海龜隻數與大小"
CONTENT = "測站,日期,數值\n一號,2020-06-01,12\n".encode()
CSV_TITLE = "2023 年河川水質"
CSV_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "parks" + CSV_TITLE))
COLUMN = "潮間帶鹽度"
CSV = f"測站,日期,{COLUMN}\n一號,2023-06-01,12\n".encode()
# With this much text, a dataset needs as many vectors as in a real catalog.
PARAGRAPH = (
    "欄位包括測站編號、日期、時間、數值與單位；座標採用公開的地理座標系統。"
    "缺少的數值留白，現場人員每月檢查儀器一次，並記錄更換零件的日期。"
)


def record(subject, notes, year, organization="parks", identifier=""):
    """Return a dataset as the action package_search of CKAN shows it."""
    title = f"{year} 年{subject}"
    own = str(uuid.uuid5(uuid.NAMESPACE_URL, organization + title))
    identifier = identifier or own
    time = f"{year}-06-01T08:00:00.000000"
    file = {
        "id": str(uuid.uuid5(uuid.NAMESPACE_URL, identifier)),
        "package_id": identifier,
        "name": f"{title}.csv",
        "description": "",
        "format": "CSV",
        "url": f"https://ckan.example.org/files/{identifier}.csv",
        "url_type": None,
        "mimetype": "text/csv",
        "size": len(CONTENT),
        "state": "active",
        "created": time,
        "last_modified": time,
        "position": 0,
    }
    if identifier == CSV_ID:
        # Make this file the newest, so the refresh reads it in its three.
        file["last_modified"] = "2023-06-02T08:00:00.000000"
        file["size"] = len(CSV)
    tags = [{"name": subject, "display_name": subject, "state": "active"}]
    return {
        "id": identifier,
        "name": identifier[:18],
        "title": title,
        "notes": f"{notes}。資料涵蓋 {year} 年全年。\n\n{PARAGRAPH * 12}",
        "type": "dataset",
        "state": "active",
        "private": False,
        "license_id": "cc-by",
        "license_title": "Creative Commons Attribution",
        "isopen": True,
        "metadata_created": time,
        "metadata_modified": time,
        "organization": {
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, organization)),
            "name": organization,
            "title": "公園管理處",
            "type": "organization",
            "state": "active",
        },
        "tags": tags,
        "num_tags": 1,
        "resources": [file],
        "num_resources": 1,
        "groups": [],
        "extras": [{"key": "update_frequency", "value": "quarterly"}],
        "author": None,
        "maintainer": None,
        "url": None,
        "version": None,
    }


RECORDS = sorted(
    (
        record(subject, notes, year, organization)
        for organization in ("parks", "roads")
        for subject, notes in SUBJECTS.items()
        for year in YEARS
    ),
    key=lambda row: row["id"],
)


def records(folder):
    """Return all datasets, as they are on this day."""
    if not (folder / "next-day").exists():
        return RECORDS
    old = next(
        row
        for row in RECORDS
        if "公園樹木" in row["title"]
        and row["organization"]["name"] == "parks"
    )
    new = record(*CHANGED, 2016, identifier=old["id"])
    return [new if row is old else row for row in RECORDS]


class Catalog(BaseHTTPRequestHandler):
    """Answer what the first download and the nightly refresh ask of CKAN."""

    def do_GET(self):
        url = urlsplit(self.path)
        asked = dict(parse_qsl(url.query))
        rows = records(self.server.folder)
        kind = "application/json"
        if url.path == "/robots.txt":
            kind, body = "text/plain", b"User-agent: *\nCrawl-delay: 1\n"
        elif url.path.startswith("/files/"):
            kind = "text/csv"
            body = CSV if url.path == f"/files/{CSV_ID}.csv" else CONTENT
        else:
            if url.path.endswith("/package_show"):
                [result] = [row for row in rows if row["id"] == asked["id"]]
            elif url.path.endswith("/package_list"):
                result = [row["name"] for row in rows]
            else:
                result = search(rows, asked.get("fq", ""), int(asked["rows"]))
            body = json.dumps({"success": True, "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def search(rows, fq, size):
    """Read the filter and the cursor that the download sends."""
    if part := re.search(r"organization:(\w+)", fq):
        rows = [row for row in rows if row["organization"]["name"] == part[1]]
    if after := re.search(r"id:\{(\S+) TO \*\]", fq):
        rows = [row for row in rows if row["id"] > after[1]]
    return {"count": len(rows), "results": rows[:size]}


class Models(Model):
    """Answer like a good model, but only to whoever knows the key."""

    def __init__(self):
        self.requests, self.other = [], {}

    def reply_to(self, body):
        headers = self.requests[-1][1]
        if headers.get("Authorization") != f"Bearer {KEY}":
            return refusal(401)
        self.other = {}
        if COLUMN in body["messages"][-1]["content"]:
            self.other = {
                "asks_for": lambda *_: said({"asks_for": "data"}),
                "decision": lambda *_: said({"decision": "search"}),
                "kind": lambda text, schema: self.kind(
                    text, schema, topic=COLUMN
                ),
                "topic": lambda *_: said(
                    {"topic_en": ["intertidal salinity"]}
                ),
            }
        return super().reply_to(body)


def main(folder, address):
    folder = Path(folder)
    (folder / "model-key.txt").write_text(KEY + "\n")
    models = ThreadingHTTPServer((address, MODEL_PORT), handler_for(Models()))
    threading.Thread(target=models.serve_forever, daemon=True).start()
    catalog = ThreadingHTTPServer(("127.0.0.1", 443), Catalog)
    catalog.folder = folder
    tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(folder / "certificate.pem", folder / "key.pem")
    catalog.socket = tls.wrap_socket(catalog.socket, server_side=True)
    print("The stand-ins listen.", flush=True)
    catalog.serve_forever()


if __name__ == "__main__":
    main(*sys.argv[1:])
