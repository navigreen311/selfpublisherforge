import { test, expect } from "@playwright/test";
import { API_URL, BROKEN_PAGE, expectNoSeriousA11yViolations, registerAccount, signIn } from "./helpers";

/**
 * Smoke Tests (@smoke)
 *
 * Fast end-to-end checks of the core surfaces, run on every CI push. Each one
 * asserts what the user actually sees (P-24B: these used to accept any status
 * below 500, so a blank page, a 404 page or a redirect loop all passed).
 */
test.describe("Smoke Tests @smoke", () => {
  test("API health reports healthy", async ({ request }) => {
    const response = await request.get(`${API_URL}/health`);
    expect(response.status()).toBe(200);
    const body = await response.json();
    expect(body.status).toBe("healthy");
    expect(typeof body.version).toBe("string");
  });

  test("Login page shows the sign-in form", async ({ page }) => {
    const response = await page.goto("/login");
    expect(response?.status()).toBe(200);
    await expect(page).toHaveURL(/\/login/);
    await expect(page.getByText("Welcome back")).toBeVisible();
    await expect(page.getByLabel("Email")).toBeVisible();
    await expect(page.getByLabel("Password", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Sign in" })).toBeEnabled();
    await expectNoSeriousA11yViolations(page);
  });

  test("Registration page shows the sign-up form", async ({ page }) => {
    const response = await page.goto("/register");
    expect(response?.status()).toBe(200);
    await expect(page).toHaveURL(/\/register/);
    await expect(page.getByText("Create your account")).toBeVisible();
    await expect(page.getByPlaceholder("you@example.com")).toBeVisible();
    await expect(page.getByRole("button", { name: "Create account" })).toBeVisible();
    await expectNoSeriousA11yViolations(page);
  });

  test("Dashboard without a session redirects to the login form", async ({ page }) => {
    await page.goto("/dashboard");
    await expect(page).toHaveURL(/\/login/);
    await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  });

  test("A signed-in author lands on their dashboard", async ({ page, request, baseURL }) => {
    const account = await registerAccount(request, "dashboard");
    await signIn(page, account, baseURL!);

    await page.goto("/dashboard");
    await expect(page).toHaveURL(/\/dashboard/);
    const main = page.locator("main#main-content");
    await expect(main.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
    await expect(main).not.toContainText(BROKEN_PAGE);
    // The sidebar is the authenticated shell, not the login page.
    await expect(page.getByRole("navigation", { name: "Main navigation" })).toBeVisible();
    await expectNoSeriousA11yViolations(page);
  });
});
