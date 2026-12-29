import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { baselineNote } from "../format.js";
import { EvidencePanel } from "./Assessment.jsx";

afterEach(cleanup);

const BREAKDOWN = {
  indicator_points: 0, compound_multiplier: 1, compound_bonus: 0, uncapped_score: 0,
  cap: 100, capped: false, cap_reason: null, max_score: 100, review_threshold: 30,
};

function renderLow(baseline) {
  return render(
    <EvidencePanel
      assessment={{ score: 0, level: "low", flagged: false, breakdown: BREAKDOWN, notTriggered: [], baseline }}
      segments={[]}
      explanation={{ status: "loading" }}
    />,
  );
}

describe("the baseline note", () => {
  it("says a low score on a weak baseline is not low risk", () => {
    expect(baselineNote("insufficient", 2, "low")).toBe("Low score, but only 2 prior transactions, so the baseline is weak.");
    expect(baselineNote("insufficient", 0, "low")).toBe("Low score, but only 0 prior transactions, so the baseline is weak.");
    expect(baselineNote("insufficient", 1, "high")).toBe("Only 1 prior transaction, so the baseline is weak.");
    expect(baselineNote("insufficient", 1, "low")).toBe("Low score, but only 1 prior transaction, so the baseline is weak.");
    expect(baselineNote("limited", 7, "low")).toBe("Low score, but only 7 prior transactions, so the baseline is limited.");
    expect(baselineNote("strong", 140, "low")).toBe("Strong baseline: 140 prior transactions to compare against.");
  });

  it("is absent when the baseline is not known, as for a message", () => {
    expect(baselineNote(null, null, "low")).toBeNull();
    renderLow(undefined);
    expect(screen.queryByText(/baseline/)).toBeNull();
  });

  it("shows next to the score, with a weak baseline emphasised", () => {
    renderLow({ strength: "insufficient", prior: 0 });
    const note = screen.getByText("Low score, but only 0 prior transactions, so the baseline is weak.");
    expect(note.className).toContain("is-weak");
    cleanup();
    renderLow({ strength: "strong", prior: 40 });
    expect(screen.getByText("Strong baseline: 40 prior transactions to compare against.").className).not.toContain("is-weak");
  });

  it("never shows an identifier", () => {
    for (const [s, n] of [["strong", 12], ["limited", 5], ["insufficient", 3]]) {
      expect(baselineNote(s, n, "low")).not.toMatch(/_|insufficient|baseline_strength/);
    }
  });
});
