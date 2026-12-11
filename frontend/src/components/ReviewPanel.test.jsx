import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api.js", async (importOriginal) => ({
  ...(await importOriginal()),
  reviewTransaction: vi.fn(),
}));

import { ApiError, reviewTransaction } from "../api.js";
import ReviewPanel from "./ReviewPanel.jsx";

const ID = "txn_000123";

function saved(decision, note = "") {
  return { transaction_id: ID, decision, note, reviewed_at: "2026-03-04T05:06:07.000001" };
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const confirmButton = () => screen.getByRole("button", { name: "Confirm flag" });
const falsePositiveButton = () => screen.getByRole("button", { name: "Mark as false positive" });

beforeEach(() => {
  reviewTransaction.mockReset();
});
afterEach(cleanup);

describe("ReviewPanel", () => {
  it("shows that nothing is decided yet, with neither button pressed", () => {
    render(<ReviewPanel transactionId={ID} />);
    expect(screen.getByText("Not reviewed yet.")).toBeTruthy();
    expect(confirmButton().getAttribute("aria-pressed")).toBe("false");
    expect(falsePositiveButton().getAttribute("aria-pressed")).toBe("false");
  });

  it("saves a confirmation with the note and shows the new decision", async () => {
    reviewTransaction.mockResolvedValue(saved("confirmed", "Customer confirmed the card was stolen."));
    render(<ReviewPanel transactionId={ID} />);

    fireEvent.change(screen.getByLabelText("Note (optional)"), {
      target: { value: "Customer confirmed the card was stolen." },
    });
    await act(async () => fireEvent.click(confirmButton()));

    expect(reviewTransaction).toHaveBeenCalledTimes(1);
    expect(reviewTransaction).toHaveBeenCalledWith(ID, {
      decision: "confirmed",
      note: "Customer confirmed the card was stolen.",
    });
    expect(screen.getByText("Flag confirmed by an analyst")).toBeTruthy();
    expect(screen.getAllByText("Customer confirmed the card was stolen.").length).toBeGreaterThan(0);
    expect(confirmButton().getAttribute("aria-pressed")).toBe("true");
    expect(falsePositiveButton().getAttribute("aria-pressed")).toBe("false");
  });

  it("shows an existing decision and lets the analyst change it", async () => {
    reviewTransaction.mockResolvedValue(saved("confirmed", "Second look: the customer was not travelling."));
    render(<ReviewPanel transactionId={ID} review={saved("false_positive", "Travelling.")} />);

    expect(screen.getByText("Marked as a false positive by an analyst")).toBeTruthy();
    expect(screen.getByLabelText("Note (optional)").value).toBe("Travelling.");
    expect(falsePositiveButton().getAttribute("aria-pressed")).toBe("true");

    fireEvent.change(screen.getByLabelText("Note (optional)"), {
      target: { value: "Second look: the customer was not travelling." },
    });
    await act(async () => fireEvent.click(confirmButton()));

    expect(reviewTransaction).toHaveBeenCalledWith(ID, {
      decision: "confirmed",
      note: "Second look: the customer was not travelling.",
    });
    expect(screen.getByText("Flag confirmed by an analyst")).toBeTruthy();
    expect(confirmButton().getAttribute("aria-pressed")).toBe("true");
    expect(falsePositiveButton().getAttribute("aria-pressed")).toBe("false");
  });

  it("disables both buttons and the note while saving", async () => {
    const pending = deferred();
    reviewTransaction.mockReturnValue(pending.promise);
    render(<ReviewPanel transactionId={ID} />);

    fireEvent.click(falsePositiveButton());
    expect(confirmButton().disabled).toBe(true);
    expect(falsePositiveButton().disabled).toBe(true);
    expect(screen.getByLabelText("Note (optional)").disabled).toBe(true);
    expect(screen.getByRole("status").textContent).toBe("Saving");
    // A second click while saving sends nothing.
    fireEvent.click(confirmButton());
    expect(reviewTransaction).toHaveBeenCalledTimes(1);

    await act(async () => pending.resolve(saved("false_positive")));
    expect(confirmButton().disabled).toBe(false);
    expect(screen.getByText("Marked as a false positive by an analyst")).toBeTruthy();
  });

  it("keeps the previous decision and says why when saving fails", async () => {
    const limited = new ApiError("http", "429", {
      status: 429,
      detail: "You've saved several reviews in the last minute. Try again shortly.",
    });
    reviewTransaction.mockImplementation(() => Promise.reject(limited));
    render(<ReviewPanel transactionId={ID} review={saved("confirmed")} />);

    await act(async () => fireEvent.click(falsePositiveButton()));

    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("The review could not be saved.");
    expect(alert.textContent).toContain("You've saved several reviews in the last minute.");
    expect(screen.getByText("Flag confirmed by an analyst")).toBeTruthy();
    expect(confirmButton().getAttribute("aria-pressed")).toBe("true");
    expect(falsePositiveButton().disabled).toBe(false);
  });

  it("never shows an identifier or a verdict", async () => {
    reviewTransaction.mockResolvedValue(saved("false_positive"));
    const { container } = render(<ReviewPanel transactionId={ID} />);
    await act(async () => fireEvent.click(falsePositiveButton()));
    const text = container.textContent;
    expect(text).not.toMatch(/false_positive|txn_|confirmed_/);
    expect(text.toLowerCase()).not.toContain("fraud");
  });
});
