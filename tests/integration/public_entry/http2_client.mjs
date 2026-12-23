// Open one HTTP/2 connection per browser and send all requests at once.
import { readFileSync } from "node:fs";
import http2 from "node:http2";
import tls from "node:tls";

const [origin, port, localAddress, ca, browsers, ...paths] =
  process.argv.slice(2);
// Browsers leave out the standard port, unlike Node.
const { host, hostname } = new URL(origin);

function status(session, path) {
  return new Promise((resolve, reject) => {
    const request = session.request({ ":authority": host, ":path": path });
    let headers;
    request.on("response", (received) => (headers = received));
    request.on("end", () => resolve(headers[":status"]));
    request.on("error", reject);
    request.resume();
  });
}

async function open() {
  const session = http2.connect(origin, {
    createConnection: () =>
      tls.connect({
        ALPNProtocols: ["h2"],
        ca: readFileSync(ca),
        host: "127.0.0.1",
        localAddress,
        port,
        servername: hostname,
      }),
  });
  const replies = await Promise.all(paths.map((path) => status(session, path)));
  session.close();
  return replies;
}

const all = Array.from({ length: Number(browsers) }, open);
console.log(JSON.stringify(await Promise.all(all)));
