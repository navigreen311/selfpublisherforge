"use client";

import { Pin, PinOff } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { extractApiError } from "@/hooks/use-api";
import { useTranslations } from "@/hooks/use-translations";
import {
  preferenceKeys,
  useAddFavorite,
  useFavoriteLookup,
  useRemoveFavorite,
  type FavoriteType,
} from "../hooks";

export interface PinToggleProps {
  itemType: FavoriteType;
  /** A book/project UUID, or an in-app path such as "/royalties" for pages. */
  itemId: string;
  /** Optional label; books and projects default to their title. */
  label?: string;
  className?: string;
}

/**
 * Pin/unpin an item to the current user's favorites (/favorites).
 *
 * Drop it into any page header:
 *   <PinToggle itemType="project" itemId={project.id} />
 *   <PinToggle itemType="page" itemId="/royalties" label="Royalties" />
 */
export function PinToggle({ itemType, itemId, label, className }: PinToggleProps) {
  const t = useTranslations("favorites");
  const qc = useQueryClient();
  const lookup = useFavoriteLookup(itemType, itemId);
  const add = useAddFavorite();
  const remove = useRemoveFavorite();

  const pinned = lookup.data?.pinned ?? false;
  const busy = lookup.isLoading || add.isPending || remove.isPending;

  async function toggle() {
    try {
      if (pinned && lookup.data?.favorite) {
        await remove.mutateAsync(lookup.data.favorite.id);
        toast.success(t("unpinned"));
      } else {
        await add.mutateAsync({ item_type: itemType, item_id: itemId, label });
        toast.success(t("pinned"));
      }
    } catch (err) {
      toast.error(extractApiError(err));
    } finally {
      qc.invalidateQueries({ queryKey: preferenceKeys.favorite(itemType, itemId) });
    }
  }

  return (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      className={className}
      onClick={toggle}
      disabled={busy}
      aria-pressed={pinned}
      aria-label={pinned ? t("unpin") : t("pin")}
      title={pinned ? t("unpin") : t("pin")}
    >
      {pinned ? <PinOff className="h-4 w-4" /> : <Pin className="h-4 w-4" />}
      <span className="ml-1 hidden sm:inline">{pinned ? t("unpin") : t("pin")}</span>
    </Button>
  );
}
