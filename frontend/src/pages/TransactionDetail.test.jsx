import { act, cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api.js", async (importOriginal) => ({
  ...(await importOriginal()),
  getTransaction: vi.fn(),
}));

import { getTransaction } from "../api.js";
import { TransactionAssessment } from "./TransactionDetail.jsx";

function transaction({ flagged, review = null }) {
  const score = flagged ? 43.75 : 12.5;
  return {
    transaction_id: "txn_000123",
    user_id: "user_015",
    amount: 41.87,
    merchant: "Expedia",
    category: "Travel",
    timestamp: "2026-03-01T10:36:00",
    city: "Denver",
    state: "CO",
    risk_score: score,
    risk_level: flagged ? "medium" : "low",
    flagged_for_review: flagged,
    indicator_count: 1,
    top_indicator: "Velocity",
    indicators: [{ indicator: "Velocity", severity: 1, weight: score, points: score, detail: "Two purchases in 30 minutes." }],
    indicators_not_triggered: [],
    breakdown: {
      indicator_points: score,
      compound_multiplier: 1,
      compound_bonus: 0,
      uncapped_score: score,
      cap: 100,
      capped: false,
      cap_reason: null,
      max_score: 100,
      review_threshold: 30,
    },
    explanation: null,
    action: null,
    explanation_source: "no_api_key",
    review,
  };
}

async function show(txn, props = {}) {
  getTransaction.mockResolvedValue(txn);
  await act(async () => {
    render(
      <MemoryRouter>
        <TransactionAssessment id={txn.transaction_id} {...props} />
      </MemoryRouter>,
    );
  });
}

beforeAll(() => {
  // jsdom has no layout, so no ResizeObserver; the bar labels only need it to exist.
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
});
beforeEach(() => {
  getTransaction.mockReset();
});
afterEach(cleanup);

describe("Analyst review on the transaction detail page", () => {
  it("offers both decisions for a flagged transaction", async () => {
    await show(transaction({ flagged: true }), { reviewable: true });
    expect(screen.getByRole("heading", { name: "Analyst review" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Confirm flag" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Mark as false positive" })).toBeTruthy();
  });

  it("shows the stored decision", async () => {
    const review = {
      transaction_id: "txn_000123",
      decision: "false_positive",
      note: "Booked by the customer.",
      reviewed_at: "2026-03-02T09:00:00",
    };
    await show(transaction({ flagged: true, review }), { reviewable: true });
    expect(screen.getByText("Marked as a false positive by an analyst")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Mark as false positive" }).getAttribute("aria-pressed")).toBe("true");
  });

  it("offers no review for a transaction below the review threshold", async () => {
    await show(transaction({ flagged: false }), { reviewable: true });
    expect(screen.queryByRole("heading", { name: "Analyst review" })).toBeNull();
  });

  it("offers no review where the assessment is shown as a demonstration", async () => {
    await show(transaction({ flagged: true }), { headingLevel: 2 });
    expect(screen.queryByRole("heading", { name: "Analyst review" })).toBeNull();
  });
});
