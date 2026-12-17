def build_record(source, destination, metadata, options):
    record = {"destination": destination, "metadata": metadata, "jobs": []}
    for key, value in source.items():
        if key not in options.allowed or not isinstance(value, str):
            continue
        normalized = value.strip().replace("fixture", "sample").casefold()
        if normalized and normalized not in options.skipped:
            record["jobs"].append({"key": key, "value": normalized})
    record["jobs"].sort(key=lambda item: item["key"])
    return record
