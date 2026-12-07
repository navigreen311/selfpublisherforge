"use client";

import Link from "next/link";
import { BookOpen, FileText, FolderOpen, Heart, X } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/shared/ErrorState";
import { extractApiError } from "@/hooks/use-api";
import { useTranslations } from "@/hooks/use-translations";
import { PreferencesSync } from "@/modules/preferences/components/PreferencesSync";
import { useFavorites, useRemoveFavorite, type FavoriteType } from "@/modules/preferences/hooks";

const ICONS: Record<FavoriteType, typeof BookOpen> = {
  book: BookOpen,
  project: FolderOpen,
  page: FileText,
};

export default function FavoritesPage() {
  const t = useTranslations("favorites");
  const { data, isLoading, error, refetch } = useFavorites();
  const remove = useRemoveFavorite();

  async function unpin(id: string) {
    try {
      await remove.mutateAsync(id);
      toast.success(t("unpinned"));
    } catch (err) {
      toast.error(extractApiError(err));
    }
  }

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <PreferencesSync />
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
          <Heart className="h-6 w-6" aria-hidden="true" /> {t("title")}
        </h1>
        <p className="mt-1 text-sm text-muted-foreground">{t("description")}</p>
      </div>

      {isLoading ? (
        <div className="space-y-3">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-16 w-full" />
          ))}
        </div>
      ) : error ? (
        <ErrorState message={t("loadError")} onRetry={() => refetch()} />
      ) : !data || data.length === 0 ? (
        <Card>
          <CardContent className="py-10 text-center text-sm text-muted-foreground">{t("empty")}</CardContent>
        </Card>
      ) : (
        <ul className="space-y-2" aria-label={t("title")}>
          {data.map((fav) => {
            const Icon = ICONS[fav.item_type] ?? FileText;
            return (
              <li key={fav.id}>
                <Card>
                  <CardContent className="flex items-center gap-3 p-4">
                    <Icon className="h-5 w-5 shrink-0 text-muted-foreground" aria-hidden="true" />
                    <Link href={fav.href} className="flex-1 truncate font-medium hover:underline">
                      {fav.label}
                    </Link>
                    <Badge variant="outline">{t(`types.${fav.item_type}`)}</Badge>
                    <Button
                      variant="ghost"
                      size="icon"
                      aria-label={t("remove", { label: fav.label })}
                      onClick={() => unpin(fav.id)}
                      disabled={remove.isPending}
                    >
                      <X className="h-4 w-4" />
                    </Button>
                  </CardContent>
                </Card>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
