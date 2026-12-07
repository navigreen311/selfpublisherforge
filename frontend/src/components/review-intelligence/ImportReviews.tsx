"use client";

import { useState } from "react";
import { Card, CardHeader, CardTitle, CardContent, CardDescription } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { useTranslations } from "@/hooks/use-translations";
import { useImportReviews } from "@/modules/reviews/hooks";
import { ReviewSource } from "@/modules/reviews/types";
import { reviewApiErrorMessage } from "@/modules/reviews/errors";

interface ImportReviewsProps {
  books: { id: string; title: string }[];
}

const EXAMPLE = "rating,title,body,reviewer_name,review_date,source_review_id";

/**
 * Paste reviews as CSV. There is no store API behind review intelligence
 * (Amazon and Goodreads do not offer one), so this and manual entry are how
 * reviews get in.
 */
export function ImportReviews({ books }: ImportReviewsProps) {
  const t = useTranslations("reviews");
  const importReviews = useImportReviews();
  const [bookId, setBookId] = useState("");
  const [source, setSource] = useState<ReviewSource>(ReviewSource.AMAZON);
  const [csvText, setCsvText] = useState("");

  const submit = () => {
    if (!bookId || !csvText.trim()) return;
    importReviews.mutate(
      { book_id: bookId, source, csv_text: csvText },
      { onSuccess: () => setCsvText("") },
    );
  };

  const result = importReviews.data;

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-base">{t("import.title")}</CardTitle>
        <CardDescription>{t("import.subtitle")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex flex-wrap gap-2">
          <select
            className="h-8 rounded-md border bg-background px-2 text-sm"
            value={bookId}
            onChange={(e) => setBookId(e.target.value)}
            aria-label={t("import.book")}
          >
            <option value="">{t("acquisition.chooseBook")}</option>
            {books.map((b) => (
              <option key={b.id} value={b.id}>
                {b.title}
              </option>
            ))}
          </select>
          <select
            className="h-8 rounded-md border bg-background px-2 text-sm"
            value={source}
            onChange={(e) => setSource(e.target.value as ReviewSource)}
            aria-label={t("import.source")}
          >
            {Object.values(ReviewSource).map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </div>
        <Textarea
          rows={5}
          value={csvText}
          onChange={(e) => setCsvText(e.target.value)}
          placeholder={`${EXAMPLE}\n5,Loved it,Couldn't put it down,Ann,2026-11-01,R123`}
          aria-label={t("import.csv")}
          className="font-mono text-xs"
        />
        <Button size="sm" onClick={submit} disabled={!bookId || !csvText.trim() || importReviews.isPending}>
          {importReviews.isPending ? t("import.importing") : t("import.submit")}
        </Button>
        {importReviews.isError && (
          <p role="alert" className="text-sm text-destructive">
            {reviewApiErrorMessage(importReviews.error, t("import.failed"))}
          </p>
        )}
        {result && (
          <div className="text-sm" data-testid="import-result">
            <p>
              {t("import.result", {
                imported: result.imported,
                skipped: result.skipped_duplicates,
                errors: result.errors.length,
              })}
            </p>
            {result.errors.length > 0 && (
              <ul className="mt-1 list-disc list-inside text-xs text-muted-foreground">
                {result.errors.map((e) => (
                  <li key={e.row}>{t("import.rowError", { row: e.row, error: e.error })}</li>
                ))}
              </ul>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
