import { test, expect } from "@playwright/test";
import { BROKEN_PAGE, expectNoSeriousA11yViolations, registerAccount, signIn, type TestAccount } from "./helpers";

/**
 * Module pages (@smoke)
 *
 * Signs in as a freshly registered author and opens each module page,
 * asserting its own heading renders inside the dashboard shell with no error
 * or not-found page, and that axe finds no serious accessibility violation.
 * (P-24B: this used to accept any status below 500 and treated a redirect to
 * /login as a pass, so it never looked at a module page at all.)
 */
const PAGES: Array<{ path: string; heading: RegExp }> = [
  { path: "/admin", heading: /Admin Dashboard/ },
  { path: "/cover-design", heading: /Cover Design Studio/ },
  { path: "/reviews", heading: /Review Intelligence/ },
  { path: "/competitors", heading: /Competitor Analysis/ },
  { path: "/style-profiles", heading: /Style Profiles/ },
  { path: "/pricing", heading: /Pricing Automation/ },
  { path: "/analytics/portfolio", heading: /Portfolio Economics/ },
  { path: "/publishing/validation", heading: /KDP Validation/ },
  { path: "/projects", heading: /^Projects$/ },
  { path: "/settings/profile", heading: /^Settings$/ },
];

test.describe("Module pages @smoke", () => {
  let account: TestAccount;

  test.beforeAll(async ({ request }) => {
    account = await registerAccount(request, "modules");
  });

  for (const { path, heading } of PAGES) {
    test(`${path} renders its page for a signed-in author`, async ({ page, baseURL }) => {
      await signIn(page, account, baseURL!);
      const response = await page.goto(path);
      expect(response?.status()).toBe(200);
      await expect(page).toHaveURL(new RegExp(`${path.replace(/\//g, "\\/")}$`));

      const main = page.locator("main#main-content");
      await expect(main.getByRole("heading", { level: 1, name: heading })).toBeVisible();
      await expect(main).not.toContainText(BROKEN_PAGE);
      await expectNoSeriousA11yViolations(page);
    });
  }
});
