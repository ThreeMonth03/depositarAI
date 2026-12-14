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

function sendHtml(request, status, page) {
    request.headersOut["Content-Type"] = "text/html; charset=utf-8";
    request.return(status, page);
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
        sendHtml(request, 503, request.variables.vm_maintenance_page);
    }
}

function outageNavigation(request) {
    if ((request.method !== "GET" && request.method !== "HEAD")
        || request.variables.vm_maintenance_response === "json") {
        return "0";
    }
    // Quoted parameters may contain separators. Only explicit HTML ranges count.
    const accept = (request.headersIn.Accept || "").replace(/"(?:[^"\\]|\\.)*"/g, '""');
    const acceptsHtml = accept.split(",").some((range) => {
        const parameters = range.split(";");
        const media = parameters.shift();
        return media.trim().toLowerCase() === "text/html"
            && !parameters.some((value) => /^\s*q\s*=\s*0(?:\.0{0,3})?\s*$/i.test(value));
    });
    return acceptsHtml ? "1" : "0";
}

function outage(request) {
    request.headersOut["Retry-After"] = "60";
    sendHtml(request, Number(request.variables.vm_outage_status), request.variables.vm_outage_page);
}

export default { state, retryAfter, displayTime, respond, outageNavigation, outage };
