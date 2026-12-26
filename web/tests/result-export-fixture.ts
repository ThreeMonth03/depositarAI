import { expect } from "@playwright/test";

import type { Reply } from "../src/api/endpoints";
import { createResultExport } from "../src/search/export";

export const DATA_A = "data-" + "a".repeat(24);
export const DATA_B = "data-" + "b".repeat(24);

export const RECEIVED = "2026-11-12T08:00:01.000Z";
export const EXPORTED = "2026-11-12T08:01:02.000Z";

export function reply(count = 2, version = 1): Reply {
  const conditions = {
    time: {
      start: "2024",
      end: "2024",
      field: "data_coverage" as const,
      relation: "overlaps" as const,
      endpoints: "inclusive" as const,
    },
    place: null,
    formats: { mode: "any" as const, include: ["CSV"], exclude: [] },
  };
  return {
    version,
    context_used: {
      reference_time: "2026-11-12T08:00:00+00:00",
      reference_date: "2026-11-12",
      timezone: "Asia/Taipei",
    },
    result: {
      status: "ok",
      message: { text: "搜尋完成" },
      timing_ms: { total: 10 },
      state: {
        topic: "氣候",
        time: { start: "2024", end: "2024" },
        formats: { mode: "any" as const, include: ["CSV"], exclude: [] },
        unapplied_time: null,
      },
      search: {
        cards: Array.from({ length: count }, (_, index) => {
          const id = `${String(index + 1).padStart(8, "0")}-1111-4111-8111-111111111111`;
          return {
            rank: index + 1,
            dataset_id: id,
            title: `氣候資料 ${index + 1}，"引號"\n第二行`,
            url: `https://data.depositar.io/dataset/${id}`,
            snippet: "not exported: snippet sentinel",
            organization_title: index === 0 ? "研究團隊" : "",
            resource_formats: ["CSV", "PDF"],
            resource_context: [],
            temporal_coverage:
              index === 0
                ? { start: "2020", end: "2025", status: "complete" as const }
                : { start: null, end: null, status: "absent" as const },
            metadata_modified: "2025-01-01T00:00:00Z",
            condition_status:
              index === 0 ? ("match" as const) : ("unknown" as const),
            condition_parts:
              index === 0
                ? { time: "match" as const, formats: "match" as const }
                : { time: "unknown" as const, formats: "match" as const },
          };
        }),
        relevant_count: null,
        warnings: ["unknown_condition_results_retained"],
        data_version: DATA_A,
        parsed_conditions: conditions,
        applied_conditions: structuredClone(conditions),
      },
    },
  };
}

export function snapshot(input = reply(), topK = 5) {
  const result = createResultExport(input, topK, RECEIVED);
  expect(result).not.toBeNull();
  return result!;
}
