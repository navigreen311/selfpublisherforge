"use client";

import { useState, useEffect, useMemo } from "react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { useNotificationPrefs, useUpdateNotificationPrefs } from "../hooks";
import type { NotificationPrefs, NotificationPrefsUpdate } from "../types";

/*
 * Notification preferences (P-08, decision D-8).
 *
 * Everything shown here is what delivery actually uses: the backend reads and
 * writes the notification_preferences table, and GET returns the effective
 * value of every event on every channel (a toggle with no stored row is ON,
 * because delivery treats it as on). The list of events comes from the API;
 * the labels below are only display text.
 */

type Channel = "email" | "in_app";
type ChannelPrefs = Record<string, Partial<Record<Channel, boolean>>>;

// The response carries two fields the shared settings types do not list yet.
type NotificationSettings = NotificationPrefs & {
  timezone?: string;
  urgent_event_types?: string[];
};
type NotificationSettingsUpdate = NotificationPrefsUpdate & { timezone?: string };

const EVENT_LABELS: Record<string, string> = {
  book_published: "Book published successfully",
  export_completed: "Export completed",
  ai_task_completed: "AI Agent task completed",
  new_review: "New review received",
  bsr_change: "BSR change (significant)",
  price_change: "Price change executed",
  arc_review_posted: "ARC reviewer posted review",
  team_member_joined: "Team member joined",
  weekly_digest: "Weekly performance digest",
  monthly_analytics: "Monthly analytics report",
  budget_warning: "Budget/usage warnings",
  security_alert: "Security alerts",
};

function labelFor(eventId: string): string {
  return EVENT_LABELS[eventId] ?? eventId.replace(/_/g, " ");
}

function browserTimezone(): string | undefined {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone;
  } catch {
    return undefined;
  }
}

function errorMessage(error: unknown): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0] as { msg?: string };
    if (first?.msg) return first.msg;
  }
  return "Could not save your notification preferences. Please try again.";
}

export function NotificationsTab() {
  const { data, isLoading } = useNotificationPrefs();
  const notificationPrefs = data as NotificationSettings | undefined;
  const updatePrefs = useUpdateNotificationPrefs();

  const [preferences, setPreferences] = useState<ChannelPrefs>({});
  const [quietHoursStart, setQuietHoursStart] = useState("");
  const [quietHoursEnd, setQuietHoursEnd] = useState("");
  const [timezone, setTimezone] = useState("");
  const [hasChanges, setHasChanges] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    if (notificationPrefs) {
      setPreferences((notificationPrefs.preferences as ChannelPrefs) || {});
      setQuietHoursStart(notificationPrefs.quiet_hours_start || "");
      setQuietHoursEnd(notificationPrefs.quiet_hours_end || "");
      setTimezone(notificationPrefs.timezone || "");
      setHasChanges(false);
    }
  }, [notificationPrefs]);

  const eventIds = useMemo(() => Object.keys(preferences), [preferences]);
  const urgent = new Set(notificationPrefs?.urgent_event_types ?? []);
  const quietHoursIncomplete = (quietHoursStart === "") !== (quietHoursEnd === "");

  const markChanged = () => {
    setHasChanges(true);
    setSaveError(null);
  };

  const handleToggle = (eventId: string, channel: Channel) => {
    setPreferences((prev) => ({
      ...prev,
      [eventId]: { ...prev[eventId], [channel]: !(prev[eventId]?.[channel] ?? true) },
    }));
    markChanged();
  };

  const handleSave = async () => {
    const body: NotificationSettingsUpdate = {
      preferences: preferences as NotificationPrefsUpdate["preferences"],
      // An empty string clears the quiet hours on the server.
      quiet_hours_start: quietHoursStart,
      quiet_hours_end: quietHoursEnd,
    };
    if (timezone) body.timezone = timezone;
    try {
      await updatePrefs.mutateAsync(body);
      setHasChanges(false);
      setSaveError(null);
    } catch (error) {
      setSaveError(errorMessage(error));
    }
  };

  if (isLoading) {
    return (
      <div className="animate-pulse space-y-4" data-testid="notifications-loading">
        <div className="h-10 bg-gray-200 rounded w-1/3" />
        <div className="h-96 bg-gray-100 rounded" />
      </div>
    );
  }

  const localTz = browserTimezone();

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-lg font-semibold">Notification Preferences</h2>
        <p className="text-sm text-gray-500">
          Configure how you want to receive notifications about your publishing activities.
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Event Notifications</CardTitle>
        </CardHeader>
        <CardContent>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse">
              <thead>
                <tr className="border-b">
                  <th className="text-left py-3 px-4 font-medium text-gray-700">Event</th>
                  <th className="text-center py-3 px-4 font-medium text-gray-700">Email</th>
                  <th className="text-center py-3 px-4 font-medium text-gray-700">In-App</th>
                </tr>
              </thead>
              <tbody>
                {eventIds.map((eventId) => {
                  const pref = preferences[eventId] || {};
                  const label = labelFor(eventId);
                  return (
                    <tr key={eventId} className="border-b hover:bg-gray-50">
                      <td className="py-3 px-4 text-sm text-gray-900">
                        {label}
                        {urgent.has(eventId) && (
                          <span className="ml-2 text-xs text-gray-500">(sent even during quiet hours)</span>
                        )}
                      </td>
                      {(["email", "in_app"] as const).map((channel) => (
                        <td key={channel} className="py-3 px-4 text-center">
                          <div className="flex justify-center">
                            <Checkbox
                              checked={pref[channel] ?? true}
                              onCheckedChange={() => handleToggle(eventId, channel)}
                              aria-label={`${channel === "email" ? "Email" : "In-app"} notification for ${label}`}
                            />
                          </div>
                        </td>
                      ))}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Quiet Hours</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <p className="text-sm text-gray-600">
            During these hours, emails and live alerts are held and sent when quiet hours end. New
            notifications still appear in your inbox. Security alerts are always sent at once.
          </p>
          <div className="flex flex-wrap items-center gap-4">
            <div className="flex items-center gap-2">
              <Label htmlFor="quiet-hours-start" className="whitespace-nowrap">
                Start time:
              </Label>
              <Input
                id="quiet-hours-start"
                type="time"
                value={quietHoursStart}
                onChange={(e) => {
                  setQuietHoursStart(e.target.value);
                  markChanged();
                }}
                className="w-40"
              />
            </div>
            <div className="flex items-center gap-2">
              <Label htmlFor="quiet-hours-end" className="whitespace-nowrap">
                End time:
              </Label>
              <Input
                id="quiet-hours-end"
                type="time"
                value={quietHoursEnd}
                onChange={(e) => {
                  setQuietHoursEnd(e.target.value);
                  markChanged();
                }}
                className="w-40"
              />
            </div>
            {(quietHoursStart || quietHoursEnd) && (
              <Button
                type="button"
                variant="outline"
                onClick={() => {
                  setQuietHoursStart("");
                  setQuietHoursEnd("");
                  markChanged();
                }}
              >
                Turn off quiet hours
              </Button>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Label htmlFor="quiet-hours-timezone" className="whitespace-nowrap">
              Timezone:
            </Label>
            <Input
              id="quiet-hours-timezone"
              value={timezone}
              placeholder="e.g. America/New_York"
              onChange={(e) => {
                setTimezone(e.target.value);
                markChanged();
              }}
              className="w-64"
            />
            {localTz && localTz !== timezone && (
              <Button
                type="button"
                variant="outline"
                onClick={() => {
                  setTimezone(localTz);
                  markChanged();
                }}
              >
                Use {localTz}
              </Button>
            )}
          </div>
          {quietHoursIncomplete && (
            <p className="text-sm text-amber-700" role="status">
              Set both a start and an end time, or neither.
            </p>
          )}
        </CardContent>
      </Card>

      {saveError && (
        <p className="text-sm text-red-600" role="alert">
          {saveError}
        </p>
      )}

      <div className="flex justify-end">
        <Button
          onClick={handleSave}
          disabled={!hasChanges || quietHoursIncomplete || updatePrefs.isPending}
        >
          {updatePrefs.isPending ? "Saving..." : "Save Preferences"}
        </Button>
      </div>
    </div>
  );
}
