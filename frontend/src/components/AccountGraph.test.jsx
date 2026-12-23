import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api.js", async (importOriginal) => ({ ...(await importOriginal()), getNeighborhood: vi.fn() }));

import { getNeighborhood } from "../api.js";
import AccountGraph from "./AccountGraph.jsx";

const row = (id, inCase, flagged, score) => ({
  transaction_id: id, in_case: inCase, flagged_for_review: flagged, risk_score: score,
});

const MULE = {
  transaction_id: "txn_005001",
  window_days: 7,
  payee: { label: "Account 9000", kind: "account" },
  other_senders_to_payee: 2,
  payee_never_paid_before: false,
  other_payees_of_customer: 1,
  shown_limit: 8,
  nodes: [
    { id: "customer:user_009", kind: "customer", label: "Customer 009", role: "customer" },
    { id: "account:acct_9000", kind: "account", label: "Account 9000", role: "payee" },
    { id: "customer:user_003", kind: "customer", label: "Customer 003", role: "other sender" },
    { id: "customer:user_017", kind: "customer", label: "Customer 017", role: "other sender" },
    { id: "merchant:Starbucks", kind: "merchant", label: "Starbucks", role: "other payee" },
  ],
  edges: [
    { source: "customer:user_009", target: "account:acct_9000", payments: 1, flagged: 1, total: 1850.5, focal: true },
    { source: "customer:user_003", target: "account:acct_9000", payments: 1, flagged: 1, total: 1420, focal: false },
    { source: "customer:user_017", target: "account:acct_9000", payments: 2, flagged: 0, total: 2100, focal: false },
    { source: "customer:user_009", target: "merchant:Starbucks", payments: 3, flagged: 0, total: 18.4, focal: false },
  ],
};

afterEach(cleanup);
beforeEach(() => getNeighborhood.mockReset().mockResolvedValue(MULE));

describe("AccountGraph", () => {
  it("shows who else paid the payee, in readable labels only", async () => {
    render(<AccountGraph timeline={[row("txn_004990", false, false, 0), row("txn_005001", true, true, 89.9)]} />);
    expect(await screen.findByText(/2 other customers paid Account 9000/)).toBeTruthy();
    expect(getNeighborhood).toHaveBeenCalledWith("txn_005001", expect.anything());
    for (const label of ["Customer 009", "Customer 003", "Customer 017", "Account 9000"]) {
      expect(screen.getAllByText(label).length).toBeGreaterThan(0);
    }
    expect(screen.getByText(/2 payments, \$2,100\.00/)).toBeTruthy();
    expect(screen.getByText(/also paid Starbucks/)).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/user_|acct_|_/);
  });

  it("marks this case's payment and flagged ones", async () => {
    const { container } = render(<AccountGraph timeline={[row("txn_005001", true, true, 89.9)]} />);
    await screen.findByText(/other customers paid/);
    expect(container.querySelectorAll(".graph-edge-focal")).toHaveLength(1);
    expect(container.querySelectorAll(".graph-edge-flagged")).toHaveLength(2);
  });

  it("says when no one had paid the payee before", async () => {
    getNeighborhood.mockResolvedValue({ ...MULE, other_senders_to_payee: 0, payee_never_paid_before: true,
      nodes: MULE.nodes.filter((n) => n.role !== "other sender"), edges: MULE.edges.slice(0, 1) });
    render(<AccountGraph timeline={[row("txn_005001", true, true, 89.9)]} />);
    expect(await screen.findByText(/no other customer paid Account 9000\. No one had paid this account before\./)).toBeTruthy();
  });

  it("switches between the case's flagged transactions, highest risk first", async () => {
    render(<AccountGraph timeline={[row("txn_000100", true, true, 40), row("txn_000200", true, true, 75)]} />);
    await screen.findByText(/other customers paid/);
    expect(getNeighborhood).toHaveBeenLastCalledWith("txn_000200", expect.anything());
    fireEvent.click(screen.getByRole("button", { name: "Transaction 000100" }));
    await screen.findByText(/other customers paid/);
    expect(getNeighborhood).toHaveBeenLastCalledWith("txn_000100", expect.anything());
  });
});
