import type {
  FullConfig,
  Reporter,
  Suite,
  TestCase,
  TestResult,
} from "@playwright/test/reporter";

export default class TestProof implements Reporter {
  private selected = 0;
  private results = new Map<TestCase, TestResult>();

  onBegin(_config: FullConfig, suite: Suite) {
    this.selected = suite.allTests().length;
  }

  onTestEnd(test: TestCase, result: TestResult) {
    this.results.set(test, result);
  }

  onEnd() {
    let executed = 0;
    let skipped = 0;
    for (const { status } of this.results.values()) {
      if (status === "skipped") skipped++;
      else if (status !== "interrupted") executed++;
    }
    console.log(
      `\nCI_TEST_PROOF playwright browser ${this.selected} ${executed} ${skipped}`,
    );
  }
}
