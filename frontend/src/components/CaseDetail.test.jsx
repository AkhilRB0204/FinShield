import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api.js", async (importOriginal) => ({
  ...(await importOriginal()),
  getCase: vi.fn(),
  saveCaseSummary: vi.fn(),
  closeCase: vi.fn(),
  // The account graph has its own test; here it only needs an answer.
  getNeighborhood: vi.fn(() => new Promise(() => {})),
}));

import { closeCase, getCase, saveCaseSummary } from "../api.js";
import CaseDetail from "./CaseDetail.jsx";

const ID = "case-003709";

function txn(id, inCase, indicators = []) {
  return {
    transaction_id: id, user_id: "user_009", amount: 300, merchant: "GiftCardMall", category: "Gift cards",
    timestamp: "2026-11-13T12:34:00", city: "Los Angeles", state: "CA", risk_score: inCase ? 71.4 : 4.2,
    risk_level: inCase ? "high" : "low", flagged_for_review: inCase, indicator_count: indicators.length,
    top_indicator: null, in_case: inCase, reference: `Transaction ${id.slice(4)}`, indicators,
  };
}

const CASE = {
  case_id: ID, label: "Case 003709", user_id: "user_009", status: "open", status_label: "Open",
  transaction_count: 1, first_activity_at: "2026-11-13T12:34:00", last_activity_at: "2026-11-13T12:34:00",
  highest_risk_score: 71.4, summary_approved: false, window_hours: 48,
  timeline: [
    txn("txn_003700", false),
    txn("txn_003709", true, [
      { indicator: "Card testing", severity: 1, weight: 30, points: 30, detail: "Five small charges.", reference: "Indicator 1" },
    ]),
  ],
  profile: {
    user_id: "user_009", home_city: "Boston", home_state: "MA", average_amount: 52.1,
    typical_categories: ["Groceries"], active_hours: "08:00-21:59", transaction_count: 120,
  },
  reviews: [
    { transaction_id: "txn_003709", decision: "confirmed", note: "", reviewed_at: "2026-12-01T00:00:00", source: "customer" },
  ],
  confirmations: [
    { confirmation_id: "conf-003709", transaction_id: "txn_003709", user_id: "user_009",
      message: "FinShield (simulated message): Did you spend $300.00 at GiftCardMall in Los Angeles on Nov 13 at 12:34 PM UTC?",
      status: "customer_denied", status_label: "Customer said it wasn't them", created_at: "2026-12-01T00:00:00",
      expires_at: "2026-12-02T00:00:00", answered_at: "2026-12-01T00:00:00", needs_follow_up: true },
  ],
  escalated_at: "2026-12-01T00:00:00",
  summary: null, closed_at: null, close_note: "",
};

function renderCase() {
  return render(
    <MemoryRouter>
      <CaseDetail caseId={ID} />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  getCase.mockReset().mockResolvedValue(CASE);
  saveCaseSummary.mockReset();
  closeCase.mockReset();
});
afterEach(cleanup);

describe("CaseDetail", () => {
  it("shows the timeline with the case's indicators and no raw identifiers", async () => {
    renderCase();
    expect(await screen.findByText("Indicator 1")).toBeTruthy();
    expect(screen.getByText("Customer 009")).toBeTruthy();
    expect(screen.getAllByText("Transaction 003709").length).toBeGreaterThan(0);
    expect(document.body.textContent).not.toMatch(/user_|txn_|under_review|closed_fraud|customer_denied/);
  });

  it("shows the customer's answer, its source, and the escalation", async () => {
    renderCase();
    expect((await screen.findAllByText("Customer said it wasn't them")).length).toBe(2);
    const row = screen.getAllByRole("row").find((r) => r.textContent.includes("Customer said it wasn't them") && r.querySelector("td")?.textContent === "Transaction 003709" && r.cells.length === 5);
    expect(row.cells[1].textContent).toBe("Customer");
    expect(screen.getByText(/said a transaction was not theirs/)).toBeTruthy();
    expect(screen.getByText(/Did you spend \$300\.00/)).toBeTruthy();
  });

  it("drafts a summary and shows where it came from", async () => {
    saveCaseSummary.mockResolvedValue({
      ...CASE,
      status: "under_review",
      summary: { text: "One payment was flagged [Transaction 003709].", source: "template",
        fallback_reason: "no_api_key", approved: false, updated_at: "2026-12-01T00:00:00" },
    });
    renderCase();
    fireEvent.click(await screen.findByRole("button", { name: "Draft summary" }));
    expect(await screen.findByText("One payment was flagged [Transaction 003709].")).toBeTruthy();
    expect(saveCaseSummary).toHaveBeenCalledWith(ID, {});
    expect(screen.getByText("Under review")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Approve summary" })).toBeTruthy();
  });

  it("closes only after a decision is chosen", async () => {
    closeCase.mockResolvedValue({ ...CASE, status: "closed_legitimate", closed_at: "2026-12-01T00:00:00" });
    renderCase();
    const button = await screen.findByRole("button", { name: "Close case" });
    expect(button.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText("Legitimate"));
    fireEvent.click(button);
    expect((await screen.findAllByText("Closed: legitimate")).length).toBeGreaterThan(0);
    expect(closeCase).toHaveBeenCalledWith(ID, { decision: "closed_legitimate", note: "" });
  });
});
