"use client";

import { useEffect, useState } from "react";
import { format } from "date-fns";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/shared/ErrorState";
import { extractApiError } from "@/hooks/use-api";
import { useTranslations } from "@/hooks/use-translations";
import { useUIStore } from "@/lib/store";
import { PreferencesSync } from "@/modules/preferences/components/PreferencesSync";
import {
  usePreferences,
  useUpdatePreferences,
  type DateFormat,
  type Language,
  type Preferences,
  type Theme,
} from "@/modules/preferences/hooks";

const THEMES: Theme[] = ["light", "dark", "system"];
const LANGUAGES: { value: Language; label: string }[] = [
  { value: "en", label: "English" },
  { value: "es", label: "Español" },
  { value: "de", label: "Deutsch" },
];
const LANDING_PAGES = [
  { value: "/dashboard", key: "dashboard" },
  { value: "/projects", key: "projects" },
  { value: "/writing", key: "writing" },
  { value: "/favorites", key: "favorites" },
  { value: "/analytics", key: "analytics" },
  { value: "/publishing", key: "publishing" },
] as const;
const DATE_FORMATS: DateFormat[] = ["MMM d, yyyy", "MM/dd/yyyy", "dd/MM/yyyy", "yyyy-MM-dd"];

type Form = Omit<Preferences, "updated_at">;

const selectClass =
  "flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm ring-offset-background focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

export default function PreferencesSettingsPage() {
  const t = useTranslations("preferences");
  const setTheme = useUIStore((s) => s.setTheme);
  const { data, isLoading, error, refetch } = usePreferences();
  const update = useUpdatePreferences();
  const [form, setForm] = useState<Form | null>(null);

  useEffect(() => {
    if (data) {
      setForm({
        theme: data.theme,
        language: data.language,
        default_landing_page: data.default_landing_page,
        date_format: data.date_format,
      });
    }
  }, [data]);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (!form) return;
    try {
      const saved = await update.mutateAsync(form);
      setTheme(saved.theme);
      toast.success(t("saved"));
    } catch (err) {
      toast.error(extractApiError(err));
    }
  }

  const landingOptions = LANDING_PAGES.some((p) => p.value === form?.default_landing_page)
    ? LANDING_PAGES
    : [...LANDING_PAGES, { value: form?.default_landing_page ?? "/dashboard", key: null }];

  return (
    <div className="space-y-6">
      <PreferencesSync />
      <div>
        <h2 id="preferences-heading" className="text-lg font-semibold">
          {t("heading")}
        </h2>
        <p className="text-sm text-muted-foreground">{t("description")}</p>
      </div>

      {isLoading || (!form && !error) ? (
        <Skeleton className="h-64 w-full" />
      ) : error || !form ? (
        <ErrorState message={t("loadError")} onRetry={() => refetch()} />
      ) : (
        <form
          aria-labelledby="preferences-heading"
          onSubmit={save}
          className="space-y-5 rounded-lg border bg-card p-6"
        >
          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">{t("theme")}</legend>
            <div className="flex gap-4" role="radiogroup" aria-label={t("theme")}>
              {THEMES.map((value) => (
                <label key={value} className="flex items-center gap-2 text-sm">
                  <input
                    type="radio"
                    name="theme"
                    value={value}
                    checked={form.theme === value}
                    onChange={() => setForm({ ...form, theme: value })}
                  />
                  {t(`themes.${value}`)}
                </label>
              ))}
            </div>
          </fieldset>

          <div className="space-y-2">
            <Label htmlFor="pref-language">{t("language")}</Label>
            <select
              id="pref-language"
              className={selectClass}
              value={form.language}
              onChange={(e) => setForm({ ...form, language: e.target.value as Language })}
            >
              {LANGUAGES.map((l) => (
                <option key={l.value} value={l.value}>
                  {l.label}
                </option>
              ))}
            </select>
            <p className="text-xs text-muted-foreground">{t("languageNote")}</p>
          </div>

          <div className="space-y-2">
            <Label htmlFor="pref-landing">{t("landingPage")}</Label>
            <select
              id="pref-landing"
              className={selectClass}
              value={form.default_landing_page}
              onChange={(e) => setForm({ ...form, default_landing_page: e.target.value })}
            >
              {landingOptions.map((p) => (
                <option key={p.value} value={p.value}>
                  {p.key ? t(`landingPages.${p.key}`) : p.value}
                </option>
              ))}
            </select>
            <p className="text-xs text-muted-foreground">{t("landingPageNote")}</p>
          </div>

          <div className="space-y-2">
            <Label htmlFor="pref-date-format">{t("dateFormat")}</Label>
            <select
              id="pref-date-format"
              className={selectClass}
              value={form.date_format}
              onChange={(e) => setForm({ ...form, date_format: e.target.value as DateFormat })}
            >
              {DATE_FORMATS.map((f) => (
                <option key={f} value={f}>
                  {format(new Date(), f)} ({f})
                </option>
              ))}
            </select>
          </div>

          <Button type="submit" disabled={update.isPending}>
            {update.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
            {update.isPending ? t("saving") : t("save")}
          </Button>
        </form>
      )}
    </div>
  );
}
