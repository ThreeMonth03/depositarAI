// The test's own gateway: it shows headers, caches and holds requests.
import fs from "fs";

function headers(request) {
  const fields = {};
  const raw = request.rawHeadersIn;
  for (let i = 0; i < raw.length; i++) {
    const key = raw[i][0].toLowerCase();
    if (["x-real-ip", "x-forwarded-for", "forwarded"].includes(key)) {
      fields[key] = raw[i][1];
    }
  }
  request.return(200, JSON.stringify(fields));
}

function asset(request) {
  const marker = request.variables.cookie_visitor;
  if (request.args.set) {
    request.headersOut["Cache-Control"] = "public, max-age=31536000, immutable";
    request.headersOut["Set-Cookie"] = "visitor=" + marker;
  } else {
    request.headersOut["Cache-Control"] = "private, no-store";
  }
  request.return(200, marker);
}

async function hold(request) {
  const directory = request.variables.echo_dir;
  fs.appendFileSync(directory + "arrivals", ".");
  while (!fs.readFileSync(directory + "release", "utf8")) {
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  request.return(200, "released");
}

export default { headers, asset, hold };
