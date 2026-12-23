import type {
  FullConfig,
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

  onEnd() {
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
  }
}
