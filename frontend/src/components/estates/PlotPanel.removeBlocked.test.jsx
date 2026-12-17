// PlotPanel's Remove button when the page knows the plot cannot be removed (it has an outline on the site plan).
import { afterEach, describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import PlotPanel from "./PlotPanel.jsx";

vi.mock("../../api/sales.js", () => ({ getSale: vi.fn() }));
vi.mock("../common/LoadingState.jsx", () => ({ default: () => <p>Loading…</p> }));
vi.mock("../common/ErrorState.jsx", () => ({ default: () => null }));
vi.mock("../common/Money.jsx", () => ({ default: ({ value }) => <span>{value}</span> }));

afterEach(cleanup);
const ESTATE = { id: 7, name: "Green Valley" };
const PLOT = { id: 1, plot_number: "A1", status: "available", inventory_registered: true };

function renderPanel(props = {}) {
  const handlers = { onAddSale: vi.fn(), onRename: vi.fn(), onRemove: vi.fn(), onClose: vi.fn() };
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <PlotPanel estate={ESTATE} plot={PLOT} canAddSale={false} canManage {...handlers} {...props} />
    </QueryClientProvider>,
  );
  return handlers;
}

describe("Remove plot", () => {
  it("works as before when the page gives no reason", async () => {
    const { onRemove } = renderPanel();
    await userEvent.click(screen.getByRole("button", { name: "Remove plot" }));
    expect(onRemove).toHaveBeenCalledTimes(1);
    expect(document.getElementById("plot-remove-blocked")).toBeNull();
  });

  it("is disabled, with the reason beside it and tied to it, when the page gives one", async () => {
    const { onRemove } = renderPanel({ removeBlockedReason: "Plot A1 has an outline on the site plan, so it cannot be removed." });
    const button = screen.getByRole("button", { name: "Remove plot" });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("aria-describedby", "plot-remove-blocked");
    expect(document.getElementById("plot-remove-blocked")).toHaveTextContent("has an outline on the site plan");
    await userEvent.click(button);
    expect(onRemove).not.toHaveBeenCalled();
  });

  it("leaves Rename available", async () => {
    const { onRename } = renderPanel({ removeBlockedReason: "Plot A1 has an outline on the site plan, so it cannot be removed." });
    await userEvent.click(screen.getByRole("button", { name: "Rename plot" }));
    expect(onRename).toHaveBeenCalledTimes(1);
  });

  it("shows neither the button nor the reason to someone who may not manage inventory", () => {
    renderPanel({ canManage: false, removeBlockedReason: "Plot A1 has an outline on the site plan, so it cannot be removed." });
    expect(screen.queryByRole("button", { name: "Remove plot" })).toBeNull();
    expect(document.getElementById("plot-remove-blocked")).toBeNull();
  });

  it("still offers Add sale on an available plot", async () => {
    const { onAddSale } = renderPanel({ canAddSale: true });
    await userEvent.click(screen.getByRole("button", { name: "Add sale for this plot" }));
    expect(onAddSale).toHaveBeenCalledTimes(1);
  });

  it("does not offer Add sale on an unregistered available plot", () => {
    renderPanel({
      canAddSale: true,
      plot: { ...PLOT, inventory_registered: false },
    });

    expect(screen.queryByRole("button", { name: "Add sale for this plot" })).not.toBeInTheDocument();
    expect(screen.getByText("Register this plot in Estates before recording a sale.")).toBeInTheDocument();
  });
});
