"""Public CKAN pagination fixtures."""


def keyset_page(records, after_id, size):
    items = [row for row in records if row["id"] > (after_id or "")]
    return {"count": len(items), "results": items[:size]}
