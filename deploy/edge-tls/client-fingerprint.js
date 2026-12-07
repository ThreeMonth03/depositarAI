import crypto from "crypto";

function sha256(request) {
    const escaped = request.variables.ssl_client_escaped_cert;
    if (!escaped) {
        return "";
    }
    const pem = decodeURIComponent(escaped);
    const base64 = pem.replace(/-----(BEGIN|END) CERTIFICATE-----|\s/g, "");
    return crypto.createHash("sha256").update(Buffer.from(base64, "base64")).digest("hex");
}

export default { sha256 };
