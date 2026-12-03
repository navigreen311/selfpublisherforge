"use client";

import * as React from "react";
import { Loader2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { useTranslations } from "@/hooks/use-translations";
import { cn } from "@/lib/utils";

export interface BulkAction {
  /** Stable id, also used for the test id `bulk-action-<key>`. */
  key: string;
  label: string;
  icon?: React.ComponentType<{ className?: string }>;
  onClick: () => void;
  variant?: "default" | "destructive" | "outline" | "secondary";
  disabled?: boolean;
}

export interface BulkActionsToolbarProps {
  /** How many items are selected. The toolbar renders nothing at 0. */
  selectedCount: number;
  /** How many items are selectable on screen (for "select all"). */
  totalCount: number;
  onSelectAll: () => void;
  onClearSelection: () => void;
  actions: BulkAction[];
  /** Disables every action while a bulk request is in flight. */
  busy?: boolean;
  /** Extra controls (e.g. a status picker) rendered before the action buttons. */
  children?: React.ReactNode;
  className?: string;
}

/**
 * Shared toolbar for multi-select lists: selection count, select-all / clear,
 * and the actions that apply to the selection. It knows nothing about what is
 * selected -- callers pass the actions -- so any list can use it.
 */
export function BulkActionsToolbar({
  selectedCount,
  totalCount,
  onSelectAll,
  onClearSelection,
  actions,
  busy = false,
  children,
  className,
}: BulkActionsToolbarProps) {
  const t = useTranslations("bulk-ops");
  if (selectedCount <= 0) return null;

  const allSelected = totalCount > 0 && selectedCount >= totalCount;

  return (
    <div
      role="toolbar"
      aria-label={t("toolbar.label")}
      className={cn(
        "flex flex-col sm:flex-row sm:items-center gap-2 sm:gap-3 rounded-md border bg-muted/50 px-3 py-2",
        className,
      )}
    >
      <div className="flex items-center gap-2">
        <Checkbox
          checked={allSelected ? true : "indeterminate"}
          onCheckedChange={() => (allSelected ? onClearSelection() : onSelectAll())}
          aria-label={allSelected ? t("toolbar.clear") : t("toolbar.selectAll")}
        />
        <span className="text-sm font-medium" aria-live="polite">
          {t("toolbar.selected", { count: selectedCount })}
        </span>
        {busy && <Loader2 className="h-4 w-4 animate-spin" aria-label={t("toolbar.working")} />}
      </div>
      <div className="flex flex-wrap items-center gap-2 sm:ml-auto">
        {children}
        {actions.map((action) => {
          const Icon = action.icon;
          return (
            <Button
              key={action.key}
              type="button"
              size="sm"
              variant={action.variant ?? "outline"}
              onClick={action.onClick}
              disabled={busy || action.disabled}
              data-testid={`bulk-action-${action.key}`}
            >
              {Icon && <Icon className="mr-1.5 h-4 w-4" />}
              {action.label}
            </Button>
          );
        })}
        <Button
          type="button"
          size="sm"
          variant="ghost"
          onClick={onClearSelection}
          aria-label={t("toolbar.clear")}
        >
          <X className="h-4 w-4" />
        </Button>
      </div>
    </div>
  );
}

export default BulkActionsToolbar;
