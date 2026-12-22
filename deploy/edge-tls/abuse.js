import hashes from "crypto";

function network(address) {
  if (address.length === 4) {
    return Buffer.concat([Buffer.from([4]), address.subarray(0, 3)]);
  }
  if (address.length !== 16) {
    return null;
  }
  const mapped =
    address.subarray(0, 12).toString("hex") === "00000000000000000000ffff";
  if (mapped || address.readUInt16BE(0) === 0x2002) {
    const start = mapped ? 12 : 2;
    return Buffer.concat([
      Buffer.from([4]),
      address.subarray(start, start + 3),
    ]);
  }
  return Buffer.concat([Buffer.from([6]), address.subarray(0, 6)]);
}

function source(request) {
  const prefix = network(
    request.rawVariables.binary_remote_addr || Buffer.alloc(0),
  );
  if (!prefix) {
    return "";
  }
  const keys = ngx.shared.audit_keys;
  let key = keys.get("hmac");
  if (!key) {
    keys.add(
      "hmac",
      Buffer.from(crypto.getRandomValues(new Uint8Array(32))).toString("hex"),
    );
    key = keys.get("hmac");
  }
  return key
    ? hashes
        .createHmac("sha256", Buffer.from(key, "hex"))
        .update(prefix)
        .digest("hex")
        .slice(0, 32)
    : "";
}

export default { source };
