const singletons = [
    "authorization",
    "content-encoding",
    "content-length",
    "content-type",
    "cookie",
    "host",
    "origin",
    "range",
    "transfer-encoding",
    "x-search-turn",
];

function invalid(request) {
    const fields = request.rawHeadersIn;
    if (fields.length > 64) {
        return "1";
    }
    const seen = Object.create(null);
    for (let index = 0; index < fields.length; index++) {
        const name = fields[index][0].toLowerCase();
        if (singletons.indexOf(name) === -1) {
            continue;
        }
        if (seen[name]) {
            return "1";
        }
        seen[name] = true;
    }
    return "0";
}

export default { invalid };
