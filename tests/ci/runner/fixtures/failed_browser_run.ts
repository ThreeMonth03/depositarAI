// One failed and one skipped test, reported as Playwright does.
import Proof from "../../../../web/playwright-proof.ts";
const proof = new Proof();
const failed = {
  location: { file: "tests/english-ui.spec.ts", line: 175 },
  titlePath: () => ["", "browser", "english-ui.spec.ts", "light [a b]"],
  outcome: () => "unexpected",
};
const skipped = {
  annotations: [{ type: "skip", description: "fixture disabled" }],
  outcome: () => "skipped",
};
const project = { title: "browser", allTests: () => [failed, skipped] };
proof.onBegin({}, { suites: [project] });
proof.onTestEnd(failed, { status: "failed" });
proof.onTestEnd(skipped, { status: "skipped" });
proof.onEnd({ status: "failed" });
