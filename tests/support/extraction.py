"""A successful CSV extraction, before a profile is built."""


def csv_result(*, input_sha256, columns, text):
    return {
        "schema_version": 1,
        "status": "ok",
        "detected_mime": "text/csv",
        "input_sha256": input_sha256,
        "columns": columns,
        "text": text,
        "text_truncated": False,
        "rows_observed": 1,
        "rows_complete": False,
        "may_require_ocr": False,
    }
