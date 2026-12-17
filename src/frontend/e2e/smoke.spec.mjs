import { expect, test } from "@playwright/test";

test.describe("Fugue Web Orchestrator E2E Smoke", () => {
  test("renders three-zone shell, toggles MCP read-only kill switch and command palette", async ({
    page,
  }) => {
    await page.goto("/");
    await expect(page.getByText("Decision Inbox").first()).toBeVisible();

    await page.keyboard.press("Control+k");
    await expect(
      page.getByPlaceholder("Jump to view, #ticket, run, decision, or action…"),
    ).toBeVisible();
    await page.getByText("Go to GitHub Dependency & Relationship Tree").click();
    await expect(page).toHaveURL(/\/github$/);
    await expect(
      page.getByText("GitHub Work Items — Dependency & Relationship Tree"),
    ).toBeVisible();

    const mcpButton = page.getByRole("button", { name: /MCP:/ });
    await expect(mcpButton).toBeVisible();
    await mcpButton.click();
    await expect(page.getByRole("button", { name: "MCP: Read-only" })).toBeVisible();
    await page.getByRole("button", { name: "MCP: Read-only" }).click();
    await expect(page.getByRole("button", { name: "MCP: Active" })).toBeVisible();
  });

  test("creates a core decision via POST, receives it via SSE, and resolves it in the modal", async ({
    page,
    request,
  }) => {
    await page.goto("/");

    const decisionId = `e2e-dec-${Date.now()}`;
    const created = await request.post("/api/decisions", {
      headers: { Origin: "http://127.0.0.1:8420" },
      data: {
        id: decisionId,
        run_id: "e2e-run-1",
        repo: "Folt-CLI/fugue",
        ticket_number: 777,
        kind: "solution_selection",
        stage: "select",
        asked_by: "analyst",
        prompt: "E2E smoke solution selection?",
        summary: "Verify SSE delivery and modal resolution.",
        options: [
          { id: "opt_a", label: "Option A — Core service", recommended: true },
          { id: "opt_b", label: "Option B — Local helper" },
        ],
      },
    });
    expect(created.ok()).toBeTruthy();

    const card = page.getByRole("button", { name: /E2E smoke solution selection\?/ });
    await expect(card).toBeVisible();

    await card.click();
    await expect(page.getByText("Choose an action")).toBeVisible();
    await page.getByRole("button", { name: /Option A — Core service/ }).click();

    await expect(page.getByText("Choose an action")).toBeHidden();
  });

  test("opens Workspaces drawer and navigates Timeline and Usage views", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("button", { name: /Workspaces/ }).click();
    await expect(page.getByText("Workspaces & Worktree Hygiene")).toBeVisible();
    await page.keyboard.press("Escape");

    await page.getByRole("link", { name: "Execution Timeline" }).click();
    await expect(page).toHaveURL(/\/timeline$/);
    await expect(page.getByText("Execution Timeline — Parallel Run Lanes")).toBeVisible();

    await page.getByRole("link", { name: "Usage" }).click();
    await expect(page).toHaveURL(/\/usage$/);
    await expect(page.getByText("Usage — Per-Stage Time & Tokens")).toBeVisible();
  });
});
