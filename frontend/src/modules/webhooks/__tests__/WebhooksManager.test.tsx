import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import messages from "@/messages/en/webhooks.json";

// Real translations from the namespace file, so a missing key shows up as
// the raw key path and fails the text assertions below.
jest.mock("@/hooks/use-translations", () => {
  const dict = jest.requireActual("@/messages/en/webhooks.json");
  return {
    useTranslations: () => (key: string, vars?: Record<string, unknown>) => {
      const value = key.split(".").reduce<any>((acc, part) => (acc ? acc[part] : undefined), dict);
      if (typeof value !== "string") return key;
      return value.replace(/\{(\w+)\}/g, (_m: string, name: string) => String(vars?.[name] ?? ""));
    },
  };
});

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPatch = jest.fn();
const mockDelete = jest.fn();
jest.mock("@/lib/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
    patch: (...args: unknown[]) => mockPatch(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
  },
}));

import { WebhooksManager } from "../components/WebhooksManager";
import SettingsWebhooksPage from "@/app/(dashboard)/settings/webhooks/page";

const endpoint = {
  id: "ep-1",
  url: "https://hooks.example.com/spf",
  description: "CI",
  event_types: ["book.created"],
  is_active: true,
  status: "active",
  consecutive_failures: 0,
  disabled_at: null,
  disabled_reason: null,
  last_delivery_at: null,
  last_response_code: null,
  secret_rotated_at: null,
  previous_secret_expires_at: null,
  created_at: "2026-12-03T10:00:00Z",
  updated_at: null,
};

const eventTypes = [
  { type: "book.created", description: "A book was created.", emitted_by: "P-06", payload: {} },
  { type: "chapter.saved", description: "A chapter was saved.", emitted_by: "P-06", payload: {} },
  { type: "webhook.test", description: "test", emitted_by: "P-06", payload: {} },
];

const delivery = {
  id: "d-1",
  endpoint_id: "ep-1",
  event_id: "ev-1",
  event_type: "webhook.test",
  is_test: true,
  status: "failed",
  attempt_count: 1,
  max_attempts: 1,
  next_attempt_at: null,
  last_status_code: 500,
  last_error: "HTTP 500",
  completed_at: "2026-12-03T10:01:00Z",
  created_at: "2026-12-03T10:00:30Z",
};

let endpoints: Array<Record<string, unknown>>;

function routeGet(url: string) {
  if (url === "/api/v1/webhooks/endpoints") return Promise.resolve({ data: endpoints });
  if (url === "/api/v1/webhooks/event-types") return Promise.resolve({ data: eventTypes });
  if (url === "/api/v1/webhooks/endpoints/ep-1/deliveries")
    return Promise.resolve({ data: { items: [delivery], total: 1, limit: 50, offset: 0 } });
  if (url === "/api/v1/webhooks/deliveries/d-1")
    return Promise.resolve({
      data: {
        ...delivery,
        payload: { type: "webhook.test", data: { message: "hi" } },
        attempts: [
          {
            id: "a-1",
            attempt_number: 1,
            success: false,
            status_code: 500,
            latency_ms: 42,
            response_body: "upstream exploded",
            error: "HTTP 500",
            request_url: "https://hooks.example.com/spf",
            created_at: "2026-12-03T10:01:00Z",
          },
        ],
      },
    });
  return Promise.reject(new Error(`unexpected GET ${url}`));
}

function renderWithClient(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  endpoints = [];
  mockGet.mockReset().mockImplementation(routeGet);
  mockPost.mockReset();
  mockPatch.mockReset();
  mockDelete.mockReset();
  jest.spyOn(window, "confirm").mockReturnValue(true);
});

afterEach(() => jest.restoreAllMocks());

test("the page at /settings/webhooks renders the manager with translated text", async () => {
  renderWithClient(<SettingsWebhooksPage />);
  expect(screen.getByRole("heading", { name: messages.title })).toBeInTheDocument();
  expect(await screen.findByText(messages.empty)).toBeInTheDocument();
});

test("create shows the secret once, then dismissing removes it", async () => {
  const user = userEvent.setup();
  mockPost.mockImplementation((url: string, body: unknown) => {
    expect(url).toBe("/api/v1/webhooks/endpoints");
    expect(body).toEqual({ url: "https://hooks.example.com/spf", event_types: ["book.created"], description: null });
    endpoints = [endpoint];
    return Promise.resolve({ data: { ...endpoint, secret: "whsec_shown_once" } });
  });
  renderWithClient(<WebhooksManager />);
  await screen.findByText(messages.empty);

  await user.type(screen.getByPlaceholderText(messages.create.urlPlaceholder), "https://hooks.example.com/spf");
  await user.click(await screen.findByLabelText("book.created"));
  await user.click(screen.getByRole("button", { name: messages.create.submit }));

  expect(await screen.findByTestId("secret-value")).toHaveTextContent("whsec_shown_once");
  expect(screen.getByText(messages.secret.createdTitle)).toBeInTheDocument();
  expect(await screen.findByTestId("endpoint-ep-1")).toBeInTheDocument();
  // The listed endpoint never carries the secret.
  expect(within(screen.getByTestId("endpoint-ep-1")).queryByText(/whsec_/)).toBeNull();

  await user.click(screen.getByRole("button", { name: messages.secret.dismiss }));
  expect(screen.queryByTestId("secret-reveal")).toBeNull();
});

test("create validates url and events before calling the API", async () => {
  const user = userEvent.setup();
  renderWithClient(<WebhooksManager />);
  await screen.findByText(messages.empty);
  await user.click(screen.getByRole("button", { name: messages.create.submit }));
  expect(await screen.findByText(messages.create.urlRequired)).toBeInTheDocument();
  await user.type(screen.getByPlaceholderText(messages.create.urlPlaceholder), "https://hooks.example.com/x");
  await user.click(screen.getByRole("button", { name: messages.create.submit }));
  expect(await screen.findByText(messages.create.eventsRequired)).toBeInTheDocument();
  expect(mockPost).not.toHaveBeenCalled();
});

test("server refusal (SSRF) is shown to the user", async () => {
  const user = userEvent.setup();
  mockPost.mockRejectedValue({ response: { data: { message: "Webhook URL refused: non-public address" } } });
  renderWithClient(<WebhooksManager />);
  await screen.findByText(messages.empty);
  await user.type(screen.getByPlaceholderText(messages.create.urlPlaceholder), "http://169.254.169.254/");
  await user.click(screen.getByLabelText(messages.create.allEvents));
  await user.click(screen.getByRole("button", { name: messages.create.submit }));
  expect(await screen.findByText(/Webhook URL refused: non-public address/)).toBeInTheDocument();
  expect(mockPost.mock.calls[0][1]).toMatchObject({ event_types: ["*"] });
});

test("toggle, rotate secret, send test and delete call the real API", async () => {
  const user = userEvent.setup();
  endpoints = [endpoint];
  mockPatch.mockResolvedValue({ data: { ...endpoint, is_active: false, status: "inactive" } });
  mockPost.mockImplementation((url: string, body: unknown) => {
    if (url.endsWith("/rotate-secret")) {
      expect(body).toEqual({ overlap_hours: 24 });
      return Promise.resolve({ data: { ...endpoint, secret: "whsec_rotated" } });
    }
    if (url.endsWith("/test"))
      return Promise.resolve({ data: { delivery_id: "d-1", event_id: "ev-1", status: "pending", message: "q" } });
    return Promise.reject(new Error(url));
  });
  mockDelete.mockResolvedValue({ data: null });
  renderWithClient(<WebhooksManager />);
  const row = await screen.findByTestId("endpoint-ep-1");

  await user.click(within(row).getByRole("switch", { name: messages.actions.toggle }));
  await waitFor(() =>
    expect(mockPatch).toHaveBeenCalledWith("/api/v1/webhooks/endpoints/ep-1", { is_active: false })
  );

  await user.click(within(row).getByRole("button", { name: messages.actions.rotate }));
  expect(await screen.findByTestId("secret-value")).toHaveTextContent("whsec_rotated");
  expect(screen.getByText(messages.secret.rotatedTitle)).toBeInTheDocument();

  await user.click(within(row).getByRole("button", { name: messages.actions.sendTest }));
  expect(await within(row).findByText(messages.actions.testQueued)).toBeInTheDocument();
  expect(mockPost).toHaveBeenCalledWith("/api/v1/webhooks/endpoints/ep-1/test");

  await user.click(within(row).getByRole("button", { name: messages.actions.delete }));
  await waitFor(() => expect(mockDelete).toHaveBeenCalledWith("/api/v1/webhooks/endpoints/ep-1"));
});

test("delivery log lists deliveries and shows attempts", async () => {
  const user = userEvent.setup();
  endpoints = [endpoint];
  renderWithClient(<WebhooksManager />);
  const row = await screen.findByTestId("endpoint-ep-1");
  await user.click(within(row).getByRole("button", { name: messages.actions.deliveries }));

  const panel = await screen.findByTestId("deliveries-ep-1");
  expect(await within(panel).findByText("webhook.test")).toBeInTheDocument();
  expect(within(panel).getByText(messages.deliveryStatus.failed, { selector: "div" })).toBeInTheDocument();
  expect(within(panel).getByText("1/1")).toBeInTheDocument();

  await user.click(within(panel).getByRole("button", { name: messages.deliveries.view }));
  const detail = await screen.findByTestId("delivery-detail");
  expect(await within(detail).findByText("upstream exploded")).toBeInTheDocument();
  expect(within(detail).getByText("42 ms")).toBeInTheDocument();

  await user.click(within(panel).getByRole("button", { name: messages.deliveryStatus.failed }));
  await waitFor(() =>
    expect(mockGet).toHaveBeenCalledWith("/api/v1/webhooks/endpoints/ep-1/deliveries", {
      params: { limit: 50, status: "failed" },
    })
  );
});

test("a disabled endpoint shows why", async () => {
  endpoints = [
    {
      ...endpoint,
      is_active: false,
      status: "disabled",
      disabled_at: "2026-12-03T11:00:00Z",
      disabled_reason: "disabled after 20 consecutive failed deliveries",
    },
  ];
  renderWithClient(<WebhooksManager />);
  const row = await screen.findByTestId("endpoint-ep-1");
  expect(within(row).getByText(messages.status.disabled)).toBeInTheDocument();
  expect(within(row).getByText(/disabled after 20 consecutive failed deliveries/)).toBeInTheDocument();
});
