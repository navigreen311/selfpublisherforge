"use client";

import { useState, type FormEvent } from "react";
import { Download, Trash2 } from "lucide-react";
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
import { formatMoney } from "@/modules/royalties/hooks";
import {
  downloadEstimatesCsv,
  useCreateExpense,
  useDeleteExpense,
  useExpenseCategories,
  useExpenses,
  useQuarterlyEstimates,
} from "../hooks";
import type { EstimateParams } from "../types";
import { TaxDisclaimer } from "./TaxDisclaimer";

const SELECT_CLASS =
  "flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm ring-offset-background focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

function percent(fraction: string): string {
  const value = Number(fraction) * 100;
  return Number.isFinite(value) ? String(Math.round(value * 100) / 100) : fraction;
}

function ExpenseForm({ year }: { year: number }) {
  const t = useTranslations("tax");
  const categories = useExpenseCategories();
  const create = useCreateExpense();
  const [error, setError] = useState<string | null>(null);
  const [form, setForm] = useState({
    category: "editing",
    description: "",
    vendor: "",
    amount: "",
    currency: "USD",
    expense_date: `${year}-01-01`,
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    create.mutate(
      { ...form, vendor: form.vendor || null, currency: form.currency.toUpperCase() },
      {
        onSuccess: () => setForm((f) => ({ ...f, description: "", vendor: "", amount: "" })),
        onError: (err) => setError(t("expenses.saveFailed", { message: extractApiError(err) })),
      },
    );
  }

  return (
    <form onSubmit={onSubmit} className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6 lg:items-end">
      <div className="space-y-1">
        <Label htmlFor="expense-category">{t("expenses.category")}</Label>
        <select
          id="expense-category"
          className={SELECT_CLASS}
          value={form.category}
          onChange={(e) => setForm({ ...form, category: e.target.value })}
        >
          {(categories.data ?? [form.category]).map((c) => (
            <option key={c} value={c}>
              {t(`expenses.categories.${c}`)}
            </option>
          ))}
        </select>
      </div>
      <div className="space-y-1 lg:col-span-2">
        <Label htmlFor="expense-description">{t("expenses.description")}</Label>
        <Input
          id="expense-description"
          required
          maxLength={500}
          value={form.description}
          onChange={(e) => setForm({ ...form, description: e.target.value })}
        />
      </div>
      <div className="space-y-1">
        <Label htmlFor="expense-amount">{t("expenses.amount")}</Label>
        <Input
          id="expense-amount"
          required
          inputMode="decimal"
          pattern="^\d+(\.\d{1,2})?$"
          value={form.amount}
          onChange={(e) => setForm({ ...form, amount: e.target.value })}
        />
      </div>
      <div className="space-y-1">
        <Label htmlFor="expense-date">{t("expenses.date")}</Label>
        <Input
          id="expense-date"
          type="date"
          required
          value={form.expense_date}
          onChange={(e) => setForm({ ...form, expense_date: e.target.value })}
        />
      </div>
      <Button type="submit" disabled={create.isPending}>
        {create.isPending ? t("expenses.adding") : t("expenses.add")}
      </Button>
      {error && (
        <p role="alert" className="text-sm text-destructive sm:col-span-3 lg:col-span-6">
          {error}
        </p>
      )}
    </form>
  );
}

export function TaxDashboard() {
  const t = useTranslations("tax");
  const [year, setYear] = useState<number>(new Date().getFullYear());
  const [currency, setCurrency] = useState("USD");
  const [ratePercent, setRatePercent] = useState("");
  const [exportError, setExportError] = useState<string | null>(null);

  const rateFraction =
    ratePercent.trim() !== "" && Number.isFinite(Number(ratePercent))
      ? String(Number(ratePercent) / 100)
      : undefined;
  const params: EstimateParams = { tax_year: year, currency, assumed_rate: rateFraction };
  const estimates = useQuarterlyEstimates(params);
  const expenses = useExpenses(year);
  const remove = useDeleteExpense();

  async function onExport() {
    setExportError(null);
    try {
      await downloadEstimatesCsv(params);
    } catch {
      setExportError(t("estimates.exportFailed"));
    }
  }

  const data = estimates.data;

  return (
    <div className="space-y-6">
      <TaxDisclaimer text={data?.disclaimer ?? expenses.data?.disclaimer} />

      <Card>
        <CardHeader>
          <CardTitle>{t("estimates.title")}</CardTitle>
          {data && (
            <CardDescription data-testid="tax-rate-note">
              {data.rate_source === "user"
                ? t("estimates.rateUser", { rate: percent(data.assumed_rate) })
                : t("estimates.rateDefault", { rate: percent(data.assumed_rate) })}
            </CardDescription>
          )}
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-4 sm:items-end">
            <div className="space-y-1">
              <Label htmlFor="tax-year">{t("estimates.yearLabel")}</Label>
              <Input
                id="tax-year"
                type="number"
                min={2000}
                max={2100}
                value={year}
                onChange={(e) => setYear(Number(e.target.value) || new Date().getFullYear())}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="tax-currency">{t("estimates.currencyLabel")}</Label>
              <Input
                id="tax-currency"
                maxLength={3}
                value={currency}
                onChange={(e) => setCurrency(e.target.value.toUpperCase())}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="tax-rate">{t("estimates.rateLabel")}</Label>
              <Input
                id="tax-rate"
                inputMode="decimal"
                placeholder={t("estimates.ratePlaceholder")}
                value={ratePercent}
                onChange={(e) => setRatePercent(e.target.value)}
              />
            </div>
            <Button type="button" variant="outline" className="gap-1.5" onClick={onExport} disabled={!data}>
              <Download className="h-4 w-4" aria-hidden="true" />
              {t("estimates.export")}
            </Button>
          </div>
          {exportError && (
            <p role="alert" className="text-sm text-destructive">
              {exportError}
            </p>
          )}

          {estimates.isLoading && <Skeleton aria-label={t("loading")} className="h-40 w-full" />}
          {estimates.isError && (
            <p role="alert" className="text-destructive">
              {t("error")}
            </p>
          )}

          {data && (
            <>
              {!data.has_data && (
                <p className="text-sm text-muted-foreground">
                  {t("estimates.noData", { currency: data.currency, year: data.tax_year })}
                </p>
              )}
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t("estimates.quarter")}</TableHead>
                    <TableHead>{t("estimates.period")}</TableHead>
                    <TableHead>{t("estimates.due")}</TableHead>
                    <TableHead className="text-right">{t("estimates.income")}</TableHead>
                    <TableHead className="text-right">{t("estimates.expenses")}</TableHead>
                    <TableHead className="text-right">{t("estimates.net")}</TableHead>
                    <TableHead className="text-right">{t("estimates.estimate")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {data.quarters.map((q) => (
                    <TableRow key={q.quarter}>
                      <TableCell>Q{q.quarter}</TableCell>
                      <TableCell>
                        {q.period_start} &ndash; {q.period_end}
                      </TableCell>
                      <TableCell>{q.due_date}</TableCell>
                      <TableCell className="text-right">{formatMoney(q.income, data.currency)}</TableCell>
                      <TableCell className="text-right">{formatMoney(q.expenses, data.currency)}</TableCell>
                      <TableCell className="text-right">{formatMoney(q.net_profit, data.currency)}</TableCell>
                      <TableCell className="text-right font-medium">
                        {formatMoney(q.estimated_payment, data.currency)}
                      </TableCell>
                    </TableRow>
                  ))}
                  <TableRow className="font-semibold">
                    <TableCell>{t("estimates.total")}</TableCell>
                    <TableCell />
                    <TableCell />
                    <TableCell className="text-right">{formatMoney(data.annual_income, data.currency)}</TableCell>
                    <TableCell className="text-right">{formatMoney(data.annual_expenses, data.currency)}</TableCell>
                    <TableCell className="text-right">{formatMoney(data.annual_net_profit, data.currency)}</TableCell>
                    <TableCell className="text-right" data-testid="tax-annual-estimate">
                      {formatMoney(data.annual_estimated_payment, data.currency)}
                    </TableCell>
                  </TableRow>
                </TableBody>
              </Table>
              {data.excluded_currencies.map((ex) => (
                <p key={ex.currency} className="text-sm text-muted-foreground">
                  {t("estimates.excluded", {
                    currency: ex.currency,
                    royalties: ex.royalty_records,
                    expenses: ex.expenses,
                  })}
                </p>
              ))}
              <details className="text-sm">
                <summary>{t("estimates.method")}</summary>
                <p className="mt-2 text-muted-foreground" data-testid="tax-method">
                  {data.method}
                </p>
              </details>
            </>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{t("expenses.title")}</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <ExpenseForm year={year} />
          {expenses.isLoading && <Skeleton className="h-24 w-full" />}
          {expenses.data && expenses.data.items.length === 0 && (
            <p className="text-sm text-muted-foreground">{t("expenses.empty", { year })}</p>
          )}
          {expenses.data && expenses.data.items.length > 0 && (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t("expenses.date")}</TableHead>
                  <TableHead>{t("expenses.category")}</TableHead>
                  <TableHead>{t("expenses.description")}</TableHead>
                  <TableHead className="text-right">{t("expenses.amount")}</TableHead>
                  <TableHead>
                    <span className="sr-only">{t("expenses.delete")}</span>
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {expenses.data.items.map((e) => (
                  <TableRow key={e.id}>
                    <TableCell>{e.expense_date}</TableCell>
                    <TableCell>{t(`expenses.categories.${e.category}`)}</TableCell>
                    <TableCell>{e.description}</TableCell>
                    <TableCell className="text-right">{formatMoney(e.amount, e.currency)}</TableCell>
                    <TableCell className="text-right">
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        aria-label={t("expenses.deleteLabel", { description: e.description })}
                        onClick={() => remove.mutate(e.id)}
                        disabled={remove.isPending}
                      >
                        <Trash2 className="h-4 w-4" aria-hidden="true" />
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
