"use client";

import { useState } from "react";
import { Card, CardHeader, CardTitle, CardContent, CardDescription } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { useTranslations } from "@/hooks/use-translations";
import {
  useReviewWidgets,
  useCreateReviewWidget,
  useUpdateReviewWidget,
  useDeleteReviewWidget,
} from "@/modules/reviews/hooks";
import type { ReviewWidget } from "@/modules/reviews/hooks";
import { reviewApiErrorMessage } from "@/modules/reviews/errors";

const API_ORIGIN = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

/** The `<script>` tag an author pastes on their own site. */
export function widgetEmbedCode(widget: Pick<ReviewWidget, "script_path">): string {
  return `<script src="${API_ORIGIN}${widget.script_path}" async></script>`;
}

interface ReviewWidgetManagerProps {
  books: { book_id: string; title: string | null }[];
}

/**
 * Author side of the public review widget: opt a book in, copy the embed
 * code, pause it or rotate its URL. Only reviews marked "Show on widget" in
 * the review feed are ever shown publicly.
 */
export function ReviewWidgetManager({ books }: ReviewWidgetManagerProps) {
  const t = useTranslations("reviews");
  const { data: widgets, isLoading } = useReviewWidgets();
  const createWidget = useCreateReviewWidget();
  const updateWidget = useUpdateReviewWidget();
  const deleteWidget = useDeleteReviewWidget();
  const [bookId, setBookId] = useState("");
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const optedIn = new Set((widgets ?? []).map((w) => w.book_id));
  const available = books.filter((b) => !optedIn.has(b.book_id));
  const error = createWidget.error ?? updateWidget.error ?? deleteWidget.error;

  const copy = async (widget: ReviewWidget) => {
    try {
      await navigator.clipboard.writeText(widgetEmbedCode(widget));
      setCopiedId(widget.id);
    } catch {
      setCopiedId(null);
    }
  };

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-base">{t("widget.title")}</CardTitle>
        <CardDescription>{t("widget.subtitle")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          <select
            className="h-8 rounded-md border bg-background px-2 text-sm"
            value={bookId}
            onChange={(e) => setBookId(e.target.value)}
            aria-label={t("widget.book")}
          >
            <option value="">{t("acquisition.chooseBook")}</option>
            {available.map((b) => (
              <option key={b.book_id} value={b.book_id}>
                {b.title ?? t("books.untitled")}
              </option>
            ))}
          </select>
          <Button
            size="sm"
            disabled={!bookId || createWidget.isPending}
            onClick={() => createWidget.mutate({ book_id: bookId }, { onSuccess: () => setBookId("") })}
          >
            {t("widget.create")}
          </Button>
        </div>

        {error && (
          <p role="alert" className="text-sm text-destructive">
            {reviewApiErrorMessage(error, t("widget.error"))}
          </p>
        )}

        {isLoading ? (
          <div className="h-16 animate-pulse rounded-md bg-muted" />
        ) : !widgets || widgets.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("widget.empty")}</p>
        ) : (
          <ul className="space-y-3">
            {widgets.map((widget) => (
              <li key={widget.id} className="space-y-2 rounded-lg border p-3" data-testid="review-widget">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{widget.book_title ?? t("books.untitled")}</span>
                  <Badge variant={widget.enabled ? "default" : "secondary"}>
                    {widget.enabled ? t("widget.live") : t("widget.paused")}
                  </Badge>
                  <span className="text-xs text-muted-foreground">
                    {t("widget.publishedCount", { count: widget.published_review_count })}
                  </span>
                </div>
                <code className="block break-all rounded bg-muted px-2 py-1 text-xs">
                  {widgetEmbedCode(widget)}
                </code>
                <div className="flex flex-wrap gap-2">
                  <Button variant="outline" size="sm" onClick={() => copy(widget)}>
                    {copiedId === widget.id ? t("acquisition.copied") : t("widget.copyCode")}
                  </Button>
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={updateWidget.isPending}
                    onClick={() => updateWidget.mutate({ id: widget.id, updates: { enabled: !widget.enabled } })}
                  >
                    {widget.enabled ? t("widget.pause") : t("widget.resume")}
                  </Button>
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={updateWidget.isPending}
                    onClick={() => updateWidget.mutate({ id: widget.id, updates: { rotate_token: true } })}
                  >
                    {t("widget.rotate")}
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="text-destructive"
                    disabled={deleteWidget.isPending}
                    onClick={() => deleteWidget.mutate(widget.id)}
                  >
                    {t("widget.remove")}
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}
