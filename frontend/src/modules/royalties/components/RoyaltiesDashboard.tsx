"use client";

import { useState, type FormEvent } from "react";
import { Upload } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useTranslations } from "@/hooks/use-translations";
import { extractApiError } from "@/hooks/use-api";
import {
  formatMoney,
  useBookBreakdown,
  useImportRoyaltyReport,
  usePlatformBreakdown,
  useRoyaltySummary,
} from "../hooks";
import type { ImportPlatform, RoyaltyImportResult, RoyaltyWindowParams } from "../types";

const PLATFORMS: ImportPlatform[] = ["auto", "kdp", "ingram_spark", "draft2digital"];
const SELECT_CLASS =
  "flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm ring-offset-background focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

function readFileText(file: File): Promise<string> {
  if (typeof file.text === "function") return file.text();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(file);
  });
}

function ImportCard() {
  const t = useTranslations("royalties");
  const [platform, setPlatform] = useState<ImportPlatform>("auto");
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<RoyaltyImportResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const mutation = useImportRoyaltyReport();

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!file) return;
    setError(null);
    setResult(null);
    let text: string;
    try {
      text = await readFileText(file);
    } catch {
      setError(t("import.readFailed"));
      return;
    }
    mutation.mutate(
      { platform, csv_text: text, file_name: file.name },
      {
        onSuccess: (data) => setResult(data),
        onError: (err) => setError(t("import.failed", { message: extractApiError(err) })),
      },
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("import.title")}</CardTitle>
        <CardDescription>{t("import.description")}</CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={onSubmit} className="grid gap-4 sm:grid-cols-[1fr_2fr_auto] sm:items-end">
          <div className="space-y-2">
            <Label htmlFor="royalty-platform">{t("import.platformLabel")}</Label>
            <select
              id="royalty-platform"
              className={SELECT_CLASS}
              value={platform}
              onChange={(e) => setPlatform(e.target.value as ImportPlatform)}
            >
              {PLATFORMS.map((p) => (
                <option key={p} value={p}>
                  {t(`import.platforms.${p}`)}
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-2">
            <Label htmlFor="royalty-file">{t("import.fileLabel")}</Label>
            <Input
              id="royalty-file"
              type="file"
              accept=".csv,text/csv"
              onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            />
          </div>
          <Button type="submit" disabled={!file || mutation.isPending} className="gap-1.5">
            <Upload className="h-4 w-4" aria-hidden="true" />
            {mutation.isPending ? t("import.importing") : t("import.submit")}
          </Button>
        </form>
        <div aria-live="polite" className="mt-4 space-y-2 text-sm">
          {result && (
            <p data-testid="royalty-import-result">
              {t("import.result", {
                rows: result.rows_read,
                created: result.records_created,
                updated: result.records_updated,
                unchanged: result.records_unchanged,
                skipped: result.records_skipped,
              })}
            </p>
          )}
          {result && result.errors.length > 0 && (
            <details>
              <summary>{t("import.skippedRows")}</summary>
              <ul className="ml-4 list-disc text-muted-foreground">
                {result.errors.slice(0, 20).map((e) => (
                  <li key={e}>{e}</li>
                ))}
              </ul>
            </details>
          )}
          {error && (
            <p role="alert" className="text-destructive">
              {error}
            </p>
          )}
        </div>
      </CardContent>
    </Card>
  );
}

function platformName(t: (key: string) => string, platform: string): string {
  const known = ["kdp", "ingram_spark", "draft2digital"];
  return known.includes(platform) ? t(`platformNames.${platform}`) : platform;
}

export function RoyaltiesDashboard() {
  const t = useTranslations("royalties");
  const [range, setRange] = useState<RoyaltyWindowParams>({});
  const summary = useRoyaltySummary(range);
  const platforms = usePlatformBreakdown(range);
  const books = useBookBreakdown(range);

  const loading = summary.isLoading || platforms.isLoading || books.isLoading;
  const failed = summary.isError || platforms.isError || books.isError;

  return (
    <div className="space-y-6">
      <ImportCard />

      <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
        <div className="space-y-1">
          <Label htmlFor="royalty-start">{t("window.start")}</Label>
          <Input
            id="royalty-start"
            type="date"
            value={range.start ?? ""}
            onChange={(e) => setRange((r) => ({ ...r, start: e.target.value || undefined }))}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="royalty-end">{t("window.end")}</Label>
          <Input
            id="royalty-end"
            type="date"
            value={range.end ?? ""}
            onChange={(e) => setRange((r) => ({ ...r, end: e.target.value || undefined }))}
          />
        </div>
        <p className="text-xs text-muted-foreground sm:pb-2">{t("window.basis")}</p>
      </div>

      {loading && (
        <div aria-label={t("loading")} className="space-y-3">
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-48 w-full" />
        </div>
      )}

      {!loading && failed && (
        <p role="alert" className="text-destructive">
          {t("error")}
        </p>
      )}

      {!loading && !failed && summary.data && !summary.data.has_data && (
        <Card>
          <CardContent className="py-12 text-center">
            <h2 className="text-lg font-semibold">{t("empty.title")}</h2>
            <p className="text-muted-foreground">{t("empty.description")}</p>
          </CardContent>
        </Card>
      )}

      {!loading && !failed && summary.data?.has_data && (
        <>
          <Card>
            <CardHeader>
              <CardTitle>{t("summary.title")}</CardTitle>
              <CardDescription>{t("summary.byCurrency")}</CardDescription>
            </CardHeader>
            <CardContent className="grid gap-4 sm:grid-cols-3">
              {summary.data.totals.map((total) => (
                <div key={total.currency} className="rounded-md border p-4" data-testid="royalty-total">
                  <p className="text-sm text-muted-foreground">
                    {t("columns.net")} ({total.currency})
                  </p>
                  <p className="text-2xl font-bold">{formatMoney(total.net_revenue, total.currency)}</p>
                  <p className="text-xs text-muted-foreground">
                    {t("columns.units")}: {total.net_units.toLocaleString()}
                  </p>
                </div>
              ))}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>{t("platforms.title")}</CardTitle>
            </CardHeader>
            <CardContent>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t("platforms.platform")}</TableHead>
                    <TableHead>{t("columns.currency")}</TableHead>
                    <TableHead className="text-right">{t("columns.net")}</TableHead>
                    <TableHead className="text-right">{t("columns.units")}</TableHead>
                    <TableHead className="text-right">{t("platforms.books")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {platforms.data?.rows.map((row) => (
                    <TableRow key={`${row.platform}-${row.currency}`}>
                      <TableCell>{platformName(t, row.platform)}</TableCell>
                      <TableCell>{row.currency}</TableCell>
                      <TableCell className="text-right">{formatMoney(row.net_revenue, row.currency)}</TableCell>
                      <TableCell className="text-right">{row.net_units.toLocaleString()}</TableCell>
                      <TableCell className="text-right">{row.books}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>{t("books.title")}</CardTitle>
            </CardHeader>
            <CardContent>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t("books.book")}</TableHead>
                    <TableHead>{t("books.platforms")}</TableHead>
                    <TableHead>{t("columns.currency")}</TableHead>
                    <TableHead className="text-right">{t("columns.net")}</TableHead>
                    <TableHead className="text-right">{t("columns.units")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {books.data?.rows.map((row) => (
                    <TableRow key={`${row.book_ref}-${row.currency}`}>
                      <TableCell>
                        <span className="font-medium">{row.title}</span>
                        {!row.book_id && (
                          <span className="block text-xs text-muted-foreground">{t("books.unlinked")}</span>
                        )}
                      </TableCell>
                      <TableCell>{row.platforms.map((p) => platformName(t, p)).join(", ")}</TableCell>
                      <TableCell>{row.currency}</TableCell>
                      <TableCell className="text-right">{formatMoney(row.net_revenue, row.currency)}</TableCell>
                      <TableCell className="text-right">{row.net_units.toLocaleString()}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>{t("summary.monthly")}</CardTitle>
            </CardHeader>
            <CardContent>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t("columns.month")}</TableHead>
                    <TableHead>{t("columns.currency")}</TableHead>
                    <TableHead className="text-right">{t("columns.net")}</TableHead>
                    <TableHead className="text-right">{t("columns.units")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {summary.data.monthly.map((m) => (
                    <TableRow key={`${m.month}-${m.currency}`}>
                      <TableCell>{m.month}</TableCell>
                      <TableCell>{m.currency}</TableCell>
                      <TableCell className="text-right">{formatMoney(m.net_revenue, m.currency)}</TableCell>
                      <TableCell className="text-right">{m.net_units.toLocaleString()}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
