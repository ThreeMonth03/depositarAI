import { writeFileSync } from "node:fs";
import { relative } from "node:path";

import type {
  FullConfig,
  FullResult,
  Reporter,
  Suite,
  TestCase,
  TestResult,
} from "@playwright/test/reporter";

// Each project is a suite in scripts/ci/jobs.toml. If a project finds no tests,
// it prints no line here, and the lane fails because that suite is missing.
export default class TestProof implements Reporter {
  private projects: Suite[] = [];
  private results = new Map<TestCase, TestResult>();

  onBegin(_config: FullConfig, suite: Suite) {
    this.projects = suite.suites;
  }

  onTestEnd(test: TestCase, result: TestResult) {
    this.results.set(test, result);
  }

  onEnd(result: FullResult) {
    for (const project of this.projects) {
      const tests = project.allTests();
      if (!tests.length) continue;
      const ended = tests.map((test) => this.results.get(test)?.status);
      const skipped = ended.filter((status) => status === "skipped").length;
      const executed = ended.filter(
        (status) => status && !["skipped", "interrupted"].includes(status),
      ).length;
      console.log(
        `\nCI_TEST_PROOF playwright ${project.title} ${tests.length} ${executed} ${skipped}`,
      );
    }
    if (process.env.MAKE_TEST_REPORT) {
      const tests = this.projects.flatMap((project) => project.allTests());
      const failed = result.status === "failed" ? retry(tests) : [];
      const skipped = tests
        .filter((test) => this.results.get(test)?.status === "skipped")
        .map(
          (test) =>
            test.annotations.find((a) => a.type === "skip")?.description ??
            "no reason",
        );
      writeFileSync(
        process.env.MAKE_TEST_REPORT,
        JSON.stringify({ failed, skipped }),
      );
    }
  }
}

function retry(tests: TestCase[]) {
  const failed = tests.filter((test) => test.outcome() === "unexpected");
  if (!failed.length) return [];
  const selectors = failed.map(
    ({ location }) =>
      "web/" + relative(process.cwd(), location.file) + ":" + location.line,
  );
  // A loop can declare several cases on one line.
  const titles = failed.map((test) =>
    test
      .titlePath()
      .slice(1)
      .join(" ")
      .replace(/[.*+?^${()|[\]\\]/g, "\\$&"),
  );
  return [...new Set(selectors), "--grep=^(" + titles.join("|") + ")$"];
}
