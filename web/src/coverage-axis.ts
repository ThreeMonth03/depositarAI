import type { TemporalCoverage } from "./api/endpoints";

export function coverageYears({ start, end, status }: TemporalCoverage) {
  const first = start ?? end;
  const last = end ?? start;
  if (status === "absent" || status === "invalid" || !first || !last)
    return undefined;
  return {
    start: first.slice(0, 4),
    end: last.slice(0, 4),
  };
}

export function coverageAxis(periods: TemporalCoverage[]) {
  const missing: number[] = [];
  const spans = periods.flatMap((period, index) => {
    const years = coverageYears(period);
    if (!years) {
      missing.push(index);
      return [];
    }
    return [
      {
        index,
        from: Number(years.start),
        to: Number(years.end),
        tick: period.status === "partial",
      },
    ];
  });
  if (!spans.length) return { missing, marks: [] };
  const first = Math.min(...spans.map(({ from }) => from));
  const last = Math.max(...spans.map(({ to }) => to));
  const years = last - first + 1;
  const marks = spans.map(({ index, from, to, tick }) => ({
    index,
    tick,
    left: ((from - first) / years) * 100,
    width: ((to - from + 1) / years) * 100,
  }));
  return { first, last, marks, missing };
}
