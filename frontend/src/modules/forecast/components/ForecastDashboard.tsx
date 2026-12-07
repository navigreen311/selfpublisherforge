"use client";

import { useState } from "react";
import { Info } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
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
import { formatMoney } from "@/modules/royalties/hooks";
import { useBookForecasts, usePortfolioForecast } from "../hooks";
import type { Forecast, ForecastParams } from "../types";

function clamp(value: number, min: number, max: number, fallback: number): number {
  if (!Number.isFinite(value)) return fallback;
  return Math.min(Math.max(Math.round(value), min), max);
}

/** The basis of a forecast: always shown, with or without a number. */
function ForecastBasis({ forecast }: { forecast: Forecast }) {
  const t = useTranslations("forecast");
  return (
    <Alert data-testid="forecast-basis">
      <Info className="h-4 w-4" aria-hidden="true" />
      <AlertTitle>{t("basis.title")}</AlertTitle>
      <AlertDescription className="space-y-1">
        <p>{t("basis.method", { method: forecast.method })}</p>
        <p>
          {forecast.input_window
            ? t("basis.window", {
                start: forecast.input_window.start,
                end: forecast.input_window.end,
                months: forecast.input_window.months,
              })
            : t("basis.noWindow")}
        </p>
        <p className="text-muted-foreground">{forecast.method_description}</p>
        {forecast.trend_per_month !== null && (
          <p>{t("basis.trend", { amount: formatMoney(forecast.trend_per_month, forecast.currency) })}</p>
        )}
      </AlertDescription>
    </Alert>
  );
}

export function ForecastDashboard() {
  const t = useTranslations("forecast");
  const [params, setParams] = useState<ForecastParams>({ currency: "USD", window_months: 12, horizon_months: 3 });
  const portfolio = usePortfolioForecast(params);
  const books = useBookForecasts(params);
  const data = portfolio.data;

  return (
    <div className="space-y-6">
      <div className="grid gap-3 sm:grid-cols-3">
        <div className="space-y-1">
          <Label htmlFor="forecast-currency">{t("controls.currency")}</Label>
          <Input
            id="forecast-currency"
            maxLength={3}
            value={params.currency}
            onChange={(e) => setParams({ ...params, currency: e.target.value.toUpperCase() || "USD" })}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="forecast-window">{t("controls.window")}</Label>
          <Input
            id="forecast-window"
            type="number"
            min={6}
            max={36}
            value={params.window_months}
            onChange={(e) =>
              setParams({ ...params, window_months: clamp(Number(e.target.value), 6, 36, 12) })
            }
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="forecast-horizon">{t("controls.horizon")}</Label>
          <Input
            id="forecast-horizon"
            type="number"
            min={1}
            max={12}
            value={params.horizon_months}
            onChange={(e) =>
              setParams({ ...params, horizon_months: clamp(Number(e.target.value), 1, 12, 3) })
            }
          />
        </div>
      </div>

      {portfolio.isLoading && <Skeleton aria-label={t("loading")} className="h-48 w-full" />}
      {portfolio.isError && (
        <p role="alert" className="text-destructive">
          {t("error")}
        </p>
      )}

      {data && (
        <Card>
          <CardHeader>
            <CardTitle>{t("portfolio.title")}</CardTitle>
            {data.status === "ok" && data.projected_total !== null && (
              <CardDescription data-testid="forecast-total">
                {t("portfolio.projectedTotal", { months: params.horizon_months })}:{" "}
                <span className="font-semibold text-foreground">
                  {formatMoney(data.projected_total, data.currency)}
                </span>
              </CardDescription>
            )}
          </CardHeader>
          <CardContent className="space-y-4">
            <ForecastBasis forecast={data} />
            {data.status === "insufficient_data" ? (
              <div role="status" data-testid="forecast-not-enough">
                <p className="font-semibold">{t("notEnoughData")}</p>
                <p className="text-sm text-muted-foreground">{data.message}</p>
              </div>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t("columns.month")}</TableHead>
                    <TableHead className="text-right">{t("columns.history")}</TableHead>
                    <TableHead className="text-right">{t("columns.projected")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {data.history.map((h) => (
                    <TableRow key={`h-${h.month}`}>
                      <TableCell>{h.month}</TableCell>
                      <TableCell className="text-right">{formatMoney(h.net_revenue, data.currency)}</TableCell>
                      <TableCell />
                    </TableRow>
                  ))}
                  {(data.projections ?? []).map((p) => (
                    <TableRow key={`p-${p.month}`} className="bg-muted/40">
                      <TableCell>{p.month}</TableCell>
                      <TableCell />
                      <TableCell className="text-right font-medium">
                        {formatMoney(p.net_revenue, data.currency)}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
            {data.available_currencies.filter((c) => c !== data.currency).length > 0 && (
              <p className="text-sm text-muted-foreground">
                {t("otherCurrencies", {
                  currencies: data.available_currencies.filter((c) => c !== data.currency).join(", "),
                })}
              </p>
            )}
          </CardContent>
        </Card>
      )}

      {books.data && books.data.books.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>{t("books.title")}</CardTitle>
            {books.data.portfolio_window_end && (
              <CardDescription>{t("books.windowEnd", { month: books.data.portfolio_window_end })}</CardDescription>
            )}
          </CardHeader>
          <CardContent>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t("books.book")}</TableHead>
                  <TableHead>{t("books.window")}</TableHead>
                  <TableHead className="text-right">{t("books.status")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {books.data.books.map((b) => (
                  <TableRow key={b.book_ref}>
                    <TableCell className="font-medium">{b.title}</TableCell>
                    <TableCell>
                      {b.input_window ? `${b.input_window.start} – ${b.input_window.end}` : "—"}
                    </TableCell>
                    <TableCell className="text-right">
                      {b.status === "ok" && b.projected_total !== null
                        ? formatMoney(b.projected_total, b.currency)
                        : t("notEnoughDataShort", { months: b.months_of_history, needed: b.min_history_months })}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
