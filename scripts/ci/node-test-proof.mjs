// Count enqueued test cases and their completion events.
export default async function* proof(events) {
  const counts = {
    selected: 0,
    executed: 0,
    skipped: 0,
    cancelled: 0,
  };
  for await (const { type, data } of events) {
    // File workers also emit events. They are transport, not test cases.
    if (!data.entryFile) continue;
    if (type === "test:enqueue" && data.type === "test") counts.selected++;
    if (type === "test:summary") counts.cancelled += data.counts.cancelled;
    if (type === "test:complete" && data.details.type === "test") {
      if (data.skip) counts.skipped++;
      else counts.executed++;
    }
  }
  const { selected, executed, skipped, cancelled } = counts;
  yield `\nCI_TEST_PROOF node ${process.env.CI_TEST_SUITE} ${selected} ${executed - cancelled} ${skipped}\n`;
}
