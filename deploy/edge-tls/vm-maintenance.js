import fs from "fs";

function state(request) {
    try {
        return fs.readFileSync(request.variables.vm_maintenance_path, "utf8").trim() || "unknown";
    } catch (error) {
        return error.code === "ENOENT" ? "" : "unknown";
    }
}

function retryAfter(request) {
    const value = request.variables.vm_maintenance_state;
    if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(value)) {
        return "60";
    }
    const time = new Date(value);
    return time.getTime() > Date.now() ? time.toUTCString() : "60";
}

function displayTime(request) {
    const retry = request.variables.vm_maintenance_retry_after;
    return retry === "60"
        ? ""
        : new Date(retry).toISOString().slice(0, 16).replace("T", " ") + " UTC";
}

function respond(request) {
    request.headersOut["Retry-After"] = request.variables.vm_maintenance_retry_after;
    if (request.variables.vm_maintenance_state) {
        request.headersOut[request.variables.vm_maintenance_header] = "planned";
    }
    if (request.variables.vm_maintenance_response === "json") {
        request.headersOut["Content-Type"] = "application/json";
        request.return(503, request.variables.vm_maintenance_error);
    } else {
        request.headersOut["Content-Type"] = "text/html; charset=utf-8";
        request.return(503, request.variables.vm_maintenance_page);
    }
}

export default { state, retryAfter, displayTime, respond };
