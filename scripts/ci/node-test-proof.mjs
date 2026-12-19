// Count enqueued test cases and their completion events.
export default async function* proof(events) {
  let selected = 0;
  let executed = 0;
  let skipped = 0;
  let reasonless = 0;
  let cancelled = 0;
  for await (const { type, data } of events) {
    // File workers also emit events. They are transport, not test cases.
    if (!data.entryFile) continue;
    if (type === "test:enqueue" && data.type === "test") selected++;
    if (type === "test:summary") cancelled += data.counts.cancelled;
    if (type !== "test:complete") continue;
    if (data.skip) {
      if (data.details.type === "test") skipped++;
      if (typeof data.skip !== "string" || !data.skip.trim()) reasonless++;
    } else if (data.details.type === "test") {
      executed++;
    }
  }
  yield `\nCI_TEST_PROOF node ${process.env.CI_TEST_SUITE} ${selected} ${executed - cancelled} ${skipped} ${reasonless}\n`;
}
