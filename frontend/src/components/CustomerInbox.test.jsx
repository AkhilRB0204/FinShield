import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api.js", async (importOriginal) => ({
  ...(await importOriginal()),
  getInbox: vi.fn(),
  answerConfirmation: vi.fn(),
}));
vi.mock("../UserContext.jsx", () => ({ useUser: () => ({ users: [{ user_id: "user_009" }] }) }));

import { answerConfirmation, ApiError, getInbox } from "../api.js";
import CustomerInbox from "./CustomerInbox.jsx";

const MESSAGE = {
  confirmation_id: "conf-003709", transaction_id: "txn_003709",
  message: "FinShield (simulated message): Did you spend $412.80 at Best Buy in Phoenix on Nov 13 at 2:14 AM UTC?",
  created_at: "2026-12-01T00:00:00", expires_at: "2026-12-02T00:00:00", token: "t".repeat(43),
};

function renderInbox() {
  return render(
    <MemoryRouter>
      <CustomerInbox userId="user_009" onChooseCustomer={() => {}} />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  getInbox.mockReset().mockResolvedValue({ user_id: "user_009", simulated: true, pending: [MESSAGE], past: [] });
  answerConfirmation.mockReset();
});
afterEach(cleanup);

describe("CustomerInbox", () => {
  it("says it is a simulation and shows the message with both answers", async () => {
    renderInbox();
    expect(await screen.findByText(MESSAGE.message)).toBeTruthy();
    expect(screen.getByRole("note").textContent).toMatch(/simulation.*No text message, email or phone call is sent/);
    expect(screen.getByRole("button", { name: "Yes, this was me" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "No, this wasn't me" })).toBeTruthy();
    expect(document.body.textContent).not.toContain(MESSAGE.token);
  });

  it("sends the answer with the customer and token, then reloads", async () => {
    answerConfirmation.mockResolvedValue({});
    renderInbox();
    fireEvent.click(await screen.findByRole("button", { name: "No, this wasn't me" }));
    await vi.waitFor(() => expect(getInbox).toHaveBeenCalledTimes(2));
    expect(answerConfirmation).toHaveBeenCalledWith("conf-003709", { userId: "user_009", token: MESSAGE.token, answer: "no" });
  });

  it("shows a refused answer in plain words", async () => {
    answerConfirmation.mockRejectedValue(
      new ApiError("http", "409: answered", { status: 409, detail: "This confirmation has already been answered." }),
    );
    renderInbox();
    fireEvent.click(await screen.findByRole("button", { name: "Yes, this was me" }));
    expect((await screen.findByRole("alert")).textContent).toContain("already been answered");
  });
});
