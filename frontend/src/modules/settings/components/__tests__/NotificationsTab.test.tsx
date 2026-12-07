import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { NotificationsTab } from "../NotificationsTab";

const mutateAsync = jest.fn();
let queryState: { data: unknown; isLoading: boolean };

jest.mock("../../hooks", () => ({
  useNotificationPrefs: () => queryState,
  useUpdateNotificationPrefs: () => ({ mutateAsync, isPending: false }),
}));

const serverState = {
  preferences: {
    book_published: { email: false, in_app: true },
    weekly_digest: { email: true, in_app: false },
    security_alert: { email: true, in_app: true },
  },
  quiet_hours_start: "22:00",
  quiet_hours_end: "07:00",
  timezone: "America/New_York",
  urgent_event_types: ["security_alert"],
};

beforeEach(() => {
  mutateAsync.mockReset();
  mutateAsync.mockResolvedValue(serverState);
  queryState = { data: serverState, isLoading: false };
});

function box(name: string) {
  return screen.getByRole("checkbox", { name });
}

describe("NotificationsTab", () => {
  it("shows the stored state from the API, not unchecked defaults", () => {
    render(<NotificationsTab />);
    expect(box("Email notification for Book published successfully")).toHaveAttribute("data-state", "unchecked");
    expect(box("In-app notification for Book published successfully")).toHaveAttribute("data-state", "checked");
    expect(box("Email notification for Weekly performance digest")).toHaveAttribute("data-state", "checked");
    expect(box("In-app notification for Weekly performance digest")).toHaveAttribute("data-state", "unchecked");
    expect(screen.getByLabelText("Start time:")).toHaveValue("22:00");
    expect(screen.getByLabelText("End time:")).toHaveValue("07:00");
    expect(screen.getByLabelText("Timezone:")).toHaveValue("America/New_York");
  });

  it("lists exactly the events the API returns and marks urgent ones", () => {
    render(<NotificationsTab />);
    expect(screen.getAllByRole("row")).toHaveLength(1 + 3);
    expect(screen.getByText("(sent even during quiet hours)")).toBeInTheDocument();
  });

  it("saves a toggled opt-out together with quiet hours and timezone", async () => {
    render(<NotificationsTab />);
    const save = screen.getByRole("button", { name: "Save Preferences" });
    expect(save).toBeDisabled();

    fireEvent.click(box("Email notification for Weekly performance digest"));
    expect(save).toBeEnabled();
    fireEvent.click(save);

    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    const body = mutateAsync.mock.calls[0][0];
    expect(body.preferences.weekly_digest).toEqual({ email: false, in_app: false });
    expect(body.preferences.book_published).toEqual({ email: false, in_app: true });
    expect(body.quiet_hours_start).toBe("22:00");
    expect(body.quiet_hours_end).toBe("07:00");
    expect(body.timezone).toBe("America/New_York");
  });

  it("turns quiet hours off by sending empty times", async () => {
    render(<NotificationsTab />);
    fireEvent.click(screen.getByRole("button", { name: "Turn off quiet hours" }));
    fireEvent.click(screen.getByRole("button", { name: "Save Preferences" }));
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    const body = mutateAsync.mock.calls[0][0];
    expect(body.quiet_hours_start).toBe("");
    expect(body.quiet_hours_end).toBe("");
  });

  it("refuses to save half a quiet-hours window", () => {
    render(<NotificationsTab />);
    fireEvent.change(screen.getByLabelText("End time:"), { target: { value: "" } });
    expect(screen.getByText("Set both a start and an end time, or neither.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save Preferences" })).toBeDisabled();
  });

  it("shows the server's validation message when saving fails", async () => {
    mutateAsync.mockRejectedValue({ response: { data: { detail: [{ msg: "Value error, unknown timezone 'X'" }] } } });
    render(<NotificationsTab />);
    fireEvent.change(screen.getByLabelText("Timezone:"), { target: { value: "X" } });
    fireEvent.click(screen.getByRole("button", { name: "Save Preferences" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("unknown timezone 'X'");
  });

  it("renders a skeleton while loading", () => {
    queryState = { data: undefined, isLoading: true };
    render(<NotificationsTab />);
    expect(screen.getByTestId("notifications-loading")).toBeInTheDocument();
  });
});
