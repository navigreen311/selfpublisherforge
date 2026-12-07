"use client";

import { useEffect, useState } from "react";
import { ArrowDown, ArrowUp, BookOpen, X } from "lucide-react";
import { useTranslations } from "@/hooks/use-translations";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { EmptyState } from "@/components/shared/EmptyState";
import { ErrorState } from "@/components/shared/ErrorState";
import {
  useCandidateBooks,
  useReadThrough,
  useSeriesList,
  useSetSeriesBooks,
} from "../hooks";
import type {
  ReadThroughState,
  SeriesBook,
  SeriesMethod,
  WindowResult,
} from "../types";

const WINDOW_OPTIONS = [30, 90, 180, 365];
const TREND_WINDOWS = 4;

export function formatRate(rate: number | null): string | null {
  if (rate === null || rate === undefined) return null;
  return `${(rate * 100).toFixed(1)}%`;
}

function StateBadge({ state }: { state: ReadThroughState }) {
  const t = useTranslations("series");
  return (
    <Badge variant={state === "ok" ? "default" : "secondary"}>{t(`state.${state}`)}</Badge>
  );
}

function useReason() {
  const t = useTranslations("series");
  return (reason: string | null, minimum: number) =>
    reason ? t(`reason.${reason}`, { minimum }) : null;
}

function MethodPanel({ method }: { method: SeriesMethod }) {
  const t = useTranslations("series");
  return (
    <Card data-testid="series-method">
      <CardHeader>
        <CardTitle className="text-base">{t("method.heading")}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 text-sm text-muted-foreground">
        <p>
          <span className="font-medium text-foreground">{t("method.readers")}: </span>
          {method.readers}
        </p>
        <p>
          <span className="font-medium text-foreground">{t("method.fromBookOne")}: </span>
          {method.read_through_from_book_one}
        </p>
        <p>
          <span className="font-medium text-foreground">{t("method.fromPrevious")}: </span>
          {method.read_through_from_previous}
        </p>
        <p>
          <span className="font-medium text-foreground">{t("method.window")}: </span>
          {method.window}
        </p>
        <p>
          <span className="font-medium text-foreground">{t("method.dataSource")}: </span>
          {method.data_source}
        </p>
        <p>{t("method.minimum", { minimum: method.minimum_book_one_readers })}</p>
        <ul className="list-disc pl-5">
          {method.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}

function Funnel({ window, minimum }: { window: WindowResult; minimum: number }) {
  const t = useTranslations("series");
  const reasonText = useReason();
  const na = t("funnel.notAvailable");
  return (
    <Card data-testid="series-funnel">
      <CardHeader className="space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <CardTitle className="text-base">
            {t("funnel.heading", { start: window.start, end: window.end })}
          </CardTitle>
          <StateBadge state={window.state} />
        </div>
        <p className="text-sm text-muted-foreground">
          {t("funnel.source", { source: t(`source.${window.data_source}`) })}
        </p>
        {window.reason && (
          <p role="status" className="text-sm text-amber-700 dark:text-amber-400">
            {reasonText(window.reason, minimum)}
          </p>
        )}
      </CardHeader>
      <CardContent className="space-y-3">
        {window.steps.map((step) => {
          const rate = step.read_through_from_book_one;
          const width = rate === null ? 0 : Math.min(rate, 1) * 100;
          return (
            <div key={step.book_id} data-testid={`funnel-step-${step.position}`}>
              <div className="flex flex-wrap items-baseline justify-between gap-2 text-sm">
                <span className="font-medium">
                  {t("funnel.position", { position: step.position })} · {step.title}
                </span>
                <span>
                  {t("funnel.fromBookOne")}: {formatRate(rate) ?? na} · {t("funnel.fromPrevious")}:{" "}
                  {formatRate(step.read_through_from_previous) ?? na}
                </span>
              </div>
              <div
                className="mt-1 h-3 w-full rounded bg-muted"
                role="progressbar"
                aria-label={step.title}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={rate === null ? undefined : Math.round(width)}
              >
                <div className="h-3 rounded bg-primary" style={{ width: `${width}%` }} />
              </div>
              <p className="mt-1 text-xs text-muted-foreground">
                {t("funnel.units")}: {step.units} · {t("funnel.kenp")}: {step.kenp_pages_read} ·{" "}
                {t("funnel.readers")}: {step.readers ?? na}
                {step.reason && !window.reason ? ` · ${reasonText(step.reason, minimum)}` : ""}
              </p>
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}

function Trend({ trend }: { trend: WindowResult[] }) {
  const t = useTranslations("series");
  const na = t("funnel.notAvailable");
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">{t("trend.heading")}</CardTitle>
      </CardHeader>
      <CardContent className="overflow-x-auto">
        <Table data-testid="series-trend">
          <TableHeader>
            <TableRow>
              <TableHead>{t("trend.period")}</TableHead>
              <TableHead>{t("trend.bookOneReaders")}</TableHead>
              <TableHead>{t("trend.seriesReadThrough")}</TableHead>
              <TableHead>{t("trend.status")}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {trend.map((w) => (
              <TableRow key={w.start}>
                <TableCell>
                  {w.start} – {w.end}
                </TableCell>
                <TableCell>{w.book_one_readers ?? na}</TableCell>
                <TableCell>{formatRate(w.series_read_through) ?? na}</TableCell>
                <TableCell>
                  <StateBadge state={w.state} />
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
}

export function BookOrderEditor({ seriesId, books }: { seriesId: string; books: SeriesBook[] }) {
  const t = useTranslations("series");
  const [order, setOrder] = useState(books.map((b) => ({ book_id: b.book_id, title: b.title })));
  const [message, setMessage] = useState<string | null>(null);
  const candidates = useCandidateBooks(true);
  const save = useSetSeriesBooks(seriesId);

  useEffect(() => {
    setOrder(books.map((b) => ({ book_id: b.book_id, title: b.title })));
  }, [books]);

  const move = (index: number, delta: number) => {
    const next = [...order];
    const [item] = next.splice(index, 1);
    next.splice(index + delta, 0, item);
    setOrder(next);
  };

  const available = (candidates.data ?? []).filter(
    (c) => !order.some((o) => o.book_id === c.book_id)
  );

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">{t("books.heading")}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <ol className="space-y-2" data-testid="series-book-order">
          {order.map((book, index) => (
            <li key={book.book_id} className="flex items-center gap-2 text-sm">
              <span className="w-6 text-muted-foreground">{index + 1}.</span>
              <span className="flex-1 truncate">{book.title}</span>
              <Button
                size="icon"
                variant="ghost"
                aria-label={t("books.moveUp", { title: book.title })}
                disabled={index === 0}
                onClick={() => move(index, -1)}
              >
                <ArrowUp className="h-4 w-4" />
              </Button>
              <Button
                size="icon"
                variant="ghost"
                aria-label={t("books.moveDown", { title: book.title })}
                disabled={index === order.length - 1}
                onClick={() => move(index, 1)}
              >
                <ArrowDown className="h-4 w-4" />
              </Button>
              <Button
                size="icon"
                variant="ghost"
                aria-label={t("books.remove", { title: book.title })}
                onClick={() => setOrder(order.filter((_, i) => i !== index))}
              >
                <X className="h-4 w-4" />
              </Button>
            </li>
          ))}
        </ol>
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <label className="sr-only" htmlFor={`add-book-${seriesId}`}>
            {t("books.add")}
          </label>
          <select
            id={`add-book-${seriesId}`}
            className="h-9 flex-1 rounded-md border bg-background px-2 text-sm"
            value=""
            onChange={(e) => {
              const pick = available.find((c) => c.book_id === e.target.value);
              if (pick) setOrder([...order, { book_id: pick.book_id, title: pick.title }]);
            }}
          >
            <option value="">{t("books.addPlaceholder")}</option>
            {available.map((c) => (
              <option key={c.book_id} value={c.book_id}>
                {c.title}
                {c.kenp_page_count ? "" : ` (${t("books.noPageCount")})`}
              </option>
            ))}
          </select>
          <Button
            disabled={save.isPending}
            onClick={() => {
              setMessage(null);
              save.mutate(
                order.map((o) => o.book_id),
                {
                  onSuccess: () => setMessage(t("books.saved")),
                  onError: () => setMessage(t("books.saveError")),
                }
              );
            }}
          >
            {t("books.save")}
          </Button>
        </div>
        {message && (
          <p role="status" className="text-sm text-muted-foreground">
            {message}
          </p>
        )}
      </CardContent>
    </Card>
  );
}

function SeriesDetail({ seriesId, windowDays }: { seriesId: string; windowDays: number }) {
  const t = useTranslations("series");
  const { data, isLoading, error, refetch } = useReadThrough(seriesId, windowDays, TREND_WINDOWS);
  if (isLoading) return <Skeleton className="h-64 w-full" />;
  if (error || !data) return <ErrorState message={t("loadError")} onRetry={() => refetch()} />;
  const minimum = data.method.minimum_book_one_readers;
  return (
    <div className="space-y-4">
      <Funnel window={data.latest} minimum={minimum} />
      <Trend trend={data.trend} />
      <BookOrderEditor seriesId={seriesId} books={data.books} />
      <MethodPanel method={data.method} />
    </div>
  );
}

export function SeriesDashboard() {
  const t = useTranslations("series");
  const reasonText = useReason();
  const [windowDays, setWindowDays] = useState(90);
  const [selected, setSelected] = useState<string | null>(null);
  const { data, isLoading, error, refetch } = useSeriesList(windowDays);

  const items = data?.items ?? [];
  const activeId = selected ?? items[0]?.id ?? null;
  const minimum = data?.method.minimum_book_one_readers ?? 0;

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold">{t("title")}</h1>
          <p className="text-muted-foreground">{t("subtitle")}</p>
        </div>
        <div className="flex items-center gap-2">
          <label htmlFor="series-window" className="text-sm">
            {t("windowLabel")}
          </label>
          <select
            id="series-window"
            className="h-9 rounded-md border bg-background px-2 text-sm"
            value={windowDays}
            onChange={(e) => setWindowDays(Number(e.target.value))}
          >
            {WINDOW_OPTIONS.map((d) => (
              <option key={d} value={d}>
                {t("windowDays", { days: d })}
              </option>
            ))}
          </select>
        </div>
      </div>

      {isLoading && <Skeleton className="h-32 w-full" />}
      {!isLoading && error && <ErrorState message={t("loadError")} onRetry={() => refetch()} />}
      {!isLoading && !error && items.length === 0 && (
        <EmptyState
          icon={<BookOpen className="h-8 w-8" />}
          title={t("empty.title")}
          description={t("empty.description")}
        />
      )}

      {items.length > 0 && (
        <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
          <Card>
            <CardHeader>
              <CardTitle className="text-base">{t("list.heading")}</CardTitle>
            </CardHeader>
            <CardContent>
              <ul className="space-y-2" data-testid="series-list">
                {items.map((s) => (
                  <li key={s.id}>
                    <button
                      type="button"
                      onClick={() => setSelected(s.id)}
                      aria-pressed={s.id === activeId}
                      className={`w-full rounded-md border p-3 text-left text-sm ${
                        s.id === activeId ? "border-primary" : ""
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium">{s.name}</span>
                        <StateBadge state={s.state} />
                      </div>
                      <div className="mt-1 text-muted-foreground">
                        {t("list.books", { count: s.book_count })} · {t("list.headline")}:{" "}
                        {formatRate(s.series_read_through) ?? t("funnel.notAvailable")}
                      </div>
                      {s.reason && (
                        <div className="mt-1 text-xs text-muted-foreground">
                          {reasonText(s.reason, minimum)}
                        </div>
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            </CardContent>
          </Card>
          {activeId && <SeriesDetail seriesId={activeId} windowDays={windowDays} />}
        </div>
      )}
    </div>
  );
}

export default SeriesDashboard;
