import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./api.js", () => ({ listUsers: vi.fn(async () => []), subscribeInFlight: () => () => {} }));

import AppShell from "./AppShell.jsx";
import { UserProvider } from "./UserContext.jsx";

beforeEach(() => {
  try {
    window.localStorage.clear();
  } catch {
    // Storage may be unavailable; the toggle still works for the visit.
  }
  delete document.documentElement.dataset.theme;
});
afterEach(cleanup);

async function renderShell() {
  await act(async () => {
    render(
      <MemoryRouter>
        <UserProvider>
          <AppShell />
        </UserProvider>
      </MemoryRouter>,
    );
  });
}

describe("night watch toggle", () => {
  it("starts off, in the light theme, and says so", async () => {
    await renderShell();
    const toggle = screen.getByRole("button", { name: "Night watch" });
    expect(toggle.textContent).toBe("Night watch: off");
    expect(toggle.getAttribute("aria-pressed")).toBe("false");
    expect(document.documentElement.dataset.theme).toBe("light");
  });

  it("turns on and off, showing its state and setting aria-pressed and the theme", async () => {
    await renderShell();
    const toggle = screen.getByRole("button", { name: "Night watch" });
    fireEvent.click(toggle);
    expect(toggle.textContent).toBe("Night watch: on");
    expect(toggle.getAttribute("aria-pressed")).toBe("true");
    expect(document.documentElement.dataset.theme).toBe("night");
    fireEvent.click(toggle);
    expect(toggle.textContent).toBe("Night watch: off");
    expect(toggle.getAttribute("aria-pressed")).toBe("false");
    expect(document.documentElement.dataset.theme).toBe("light");
  });

  it("remembers the choice for the next visit", async () => {
    await renderShell();
    fireEvent.click(screen.getByRole("button", { name: "Night watch" }));
    cleanup();
    await renderShell();
    expect(screen.getByRole("button", { name: "Night watch" }).textContent).toBe("Night watch: on");
  });
});
