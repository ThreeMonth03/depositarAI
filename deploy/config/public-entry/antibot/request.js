import fs from "fs";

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

function destination(request) {
    const open = request.variables.entry_open;
    if (open && !isOpen(open)) {
        return request.variables.entry_maintenance;
    }
    return request.variables.entry_route;
}

function isOpen(path) {
    try {
        return fs.statSync(path).isFile();
    } catch (error) {
        return false;
    }
}

export default { destination, invalid };
