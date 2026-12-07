import { expect, type APIRequestContext, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

/** Backend origin. CI runs it on :8000; override for a local run on other ports. */
export const API_URL = process.env.E2E_API_URL || "http://localhost:8000";

export interface TestAccount {
  email: string;
  password: string;
  name: string;
  orgName: string;
  accessToken: string;
  refreshToken: string;
  user: Record<string, unknown>;
}

/**
 * Registers a fresh author (and organisation) through the real API. Each run
 * uses a new address, so the suite needs no seed data and never collides.
 */
export async function registerAccount(request: APIRequestContext, label = "smoke"): Promise<TestAccount> {
  const unique = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  const account = {
    email: `e2e-${label}-${unique}@example.com`,
    password: "E2e-Passw0rd!",
    name: `E2E ${label}`,
    orgName: `E2E Org ${unique}`,
  };
  const response = await request.post(`${API_URL}/api/v1/auth/register`, {
    data: { email: account.email, password: account.password, name: account.name, org_name: account.orgName },
  });
  expect(response.status(), await response.text()).toBe(201);
  const body = await response.json();
  expect(body.tokens.access_token).toBeTruthy();
  expect(body.user.email).toBe(account.email);
  return {
    ...account,
    accessToken: body.tokens.access_token,
    refreshToken: body.tokens.refresh_token,
    user: body.user,
  };
}

/**
 * Signs the browser in as `account` the way the login page does: tokens in
 * localStorage (read by the API client), the access_token cookie (read by the
 * route middleware) and the persisted auth store (read by the layout).
 */
export async function signIn(page: Page, account: TestAccount, baseURL: string): Promise<void> {
  const url = new URL(baseURL);
  await page.context().addCookies([
    { name: "access_token", value: account.accessToken, domain: url.hostname, path: "/", sameSite: "Lax" },
  ]);
  await page.addInitScript(
    ({ access, refresh, user }) => {
      window.localStorage.setItem("access_token", access);
      window.localStorage.setItem("refresh_token", refresh);
      window.localStorage.setItem(
        "auth-storage",
        JSON.stringify({ state: { user, refreshToken: refresh, isAuthenticated: true }, version: 0 })
      );
    },
    { access: account.accessToken, refresh: account.refreshToken, user: account.user }
  );
}

/** Text that means the page did not render its content. */
export const BROKEN_PAGE = /page not found|something went wrong|application error|unhandled runtime error/i;

/**
 * axe over the rendered page. Fails on serious and critical violations (the
 * ones that block a screen-reader or keyboard user); lists them by rule.
 */
export async function expectNoSeriousA11yViolations(page: Page): Promise<void> {
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
  const blocking = results.violations
    .filter((v) => v.impact === "serious" || v.impact === "critical")
    .map((v) =>
      [
        `${v.id} (${v.impact}): ${v.nodes.length} node(s)`,
        ...v.nodes.map((n) => `    ${n.target.join(" ")} :: ${(n.any[0] ?? n.all[0] ?? n.none[0])?.message ?? n.failureSummary}`),
      ].join("\n")
    );
  expect(blocking, blocking.join("\n")).toEqual([]);
}
