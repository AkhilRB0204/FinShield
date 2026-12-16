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

describe("Structured explanation on the transaction detail page", () => {
  const parts = {
    summary: "Two purchases arrived within half an hour, which is faster than this customer usually buys.",
    indicators_mentioned: ["Velocity"],
    caveats: ["Back-to-back bookings can have an innocent explanation."],
  };

  it("shows the summary, the indicators it describes and its caveats", async () => {
    await show({
      ...transaction({ flagged: true }),
      explanation: `${parts.summary} ${parts.caveats[0]}`,
      action: "Keep watching this account for further unusual activity.",
      explanation_source: "model",
      explanation_parts: parts,
    });
    expect(screen.getByText(parts.summary)).toBeTruthy();
    expect(screen.getByText("Indicators described")).toBeTruthy();
    expect(screen.getByRole("list", { name: "Caveats" }).textContent).toBe(parts.caveats[0]);
  });

  it("falls back to the plain explanation when there are no structured parts", async () => {
    await show({ ...transaction({ flagged: true }), explanation: "Assembled text.", action: "Keep watching." });
    expect(screen.getByText("Assembled text.")).toBeTruthy();
    expect(screen.queryByText("Indicators described")).toBeNull();
  });

  it("explains a rejected model reply in plain words", async () => {
    await show({
      ...transaction({ flagged: true }),
      explanation: "Assembled text.",
      action: "Keep watching.",
      explanation_source: "contradicts_assessment",
      explanation_parts: { summary: "Assembled text.", indicators_mentioned: ["Velocity"], caveats: [] },
    });
    expect(screen.getByText(/contradicted the score or risk level/)).toBeTruthy();
    expect(screen.queryByText(/contradicts_assessment/)).toBeNull();
  });
});

function rulesVersion(overrides = {}) {
  return {
    scored_with: "v1.0",
    scored_with_id: "870fcf3900be3342",
    current: "v1.0",
    current_id: "870fcf3900be3342",
    rescored_differently: false,
    current_risk_score: 43.75,
    current_risk_level: "medium",
    current_flagged_for_review: true,
    ...overrides,
  };
}

describe("Rules version on the transaction detail page", () => {
  it("says which rules scored it, and nothing more when today's rules agree", async () => {
    await show({ ...transaction({ flagged: true }), rules_version: rulesVersion() }, { reviewable: true });
    expect(screen.getByText("Scored with rules v1.0.")).toBeTruthy();
    expect(screen.queryByText(/current rules/)).toBeNull();
  });

  it("notes what the current rules would decide when they differ", async () => {
    const version = rulesVersion({
      current: "v1.1",
      current_id: "9f00aa11bb22cc33",
      rescored_differently: true,
      current_risk_score: 27.5,
      current_risk_level: "medium",
      current_flagged_for_review: false,
    });
    await show({ ...transaction({ flagged: true }), rules_version: version }, { reviewable: true });
    expect(screen.getByText("Scored with rules v1.0.")).toBeTruthy();
    expect(
      screen.getByText(
        "The current rules v1.1 would score this 27.5 (Medium) instead, and would no longer flag it for review.",
      ),
    ).toBeTruthy();
  });

  it("names unreleased rules by their version id", async () => {
    const version = rulesVersion({
      scored_with: "unreleased",
      scored_with_id: "abcdef0123456789",
      rescored_differently: true,
      current_risk_score: 43.75,
    });
    await show({ ...transaction({ flagged: true }), rules_version: version }, { reviewable: true });
    expect(screen.getByText("Scored with unreleased rules (version abcdef0123456789).")).toBeTruthy();
    expect(screen.getByText("The current rules v1.0 reach the same score through different indicators.")).toBeTruthy();
  });
});
