"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useTranslations } from "@/hooks/use-translations";
import {
  Plus,
  FolderOpen,
  AlertCircle,
  MoreHorizontal,
  Archive,
  Trash2,
  Tag,
  Download,
  FileJson,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Skeleton } from "@/components/ui/skeleton";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { BulkActionsToolbar } from "@/components/bulk/BulkActionsToolbar";
import { EmptyState } from "@/components/shared/empty-state";
import { ConfirmDialog } from "@/components/shared/confirm-dialog";
import { FilterBar } from "@/components/shared/FilterBar";
import {
  useProjects,
  useDeleteProject,
  useUpdateProject,
  type Project,
} from "@/modules/projects/hooks";
import {
  useBulkStatus,
  useBulkTags,
  useBulkDelete,
  useBulkExport,
  type BulkResult,
  type BulkExportFormat,
} from "@/modules/projects/bulk";

const BULK_STATUSES: Project["status"][] = ["draft", "active", "completed", "archived"];

function splitTags(raw: string): string[] {
  return raw
    .split(",")
    .map((tag) => tag.trim())
    .filter(Boolean);
}

type BulkNotice =
  | { kind: "result"; result: BulkResult }
  | { kind: "export"; filename: string; exported: number | null; failed: number | null }
  | { kind: "error"; message: string };

const badgeVariant = (status: string) => {
  switch (status) {
    case "active":
      return "default" as const;
    case "draft":
      return "secondary" as const;
    case "archived":
      return "outline" as const;
    default:
      return "secondary" as const;
  }
};

function ProjectCardSkeleton() {
  return (
    <Card className="h-full">
      <CardHeader className="pb-3">
        <div className="flex items-start justify-between">
          <Skeleton className="h-5 w-3/4" />
          <Skeleton className="h-5 w-16 rounded-full" />
        </div>
        <Skeleton className="h-4 w-16 mt-1" />
      </CardHeader>
      <CardContent>
        <div className="flex items-center justify-between">
          <Skeleton className="h-4 w-16" />
          <Skeleton className="h-4 w-28" />
        </div>
      </CardContent>
    </Card>
  );
}

export default function ProjectsPage() {
  const t = useTranslations("projects");
  const router = useRouter();
  const [search, setSearch] = React.useState("");
  const [typeFilter, setTypeFilter] = React.useState("all");
  const [statusFilter, setStatusFilter] = React.useState("all");
  const [sortBy, setSortBy] = React.useState("updated_desc");

  const [debouncedSearch, setDebouncedSearch] = React.useState("");

  // Delete confirmation state
  const [deleteTarget, setDeleteTarget] = React.useState<Project | null>(null);
  const [isDeleting, setIsDeleting] = React.useState(false);

  // Archive confirmation state
  const [archiveTarget, setArchiveTarget] = React.useState<Project | null>(null);
  const [isArchiving, setIsArchiving] = React.useState(false);

  const deleteProject = useDeleteProject();
  const updateProject = useUpdateProject();

  // Bulk selection (P-26)
  const tb = useTranslations("bulk-ops");
  const [selected, setSelected] = React.useState<Set<string>>(() => new Set());
  const [bulkStatusValue, setBulkStatusValue] = React.useState("");
  const [tagDialogOpen, setTagDialogOpen] = React.useState(false);
  const [tagsToAdd, setTagsToAdd] = React.useState("");
  const [tagsToRemove, setTagsToRemove] = React.useState("");
  const [tagError, setTagError] = React.useState<string | null>(null);
  const [bulkDeleteOpen, setBulkDeleteOpen] = React.useState(false);
  const [notice, setNotice] = React.useState<BulkNotice | null>(null);
  const bulkStatus = useBulkStatus();
  const bulkTags = useBulkTags();
  const bulkDelete = useBulkDelete();
  const bulkExport = useBulkExport();
  const bulkBusy =
    bulkStatus.isPending || bulkTags.isPending || bulkDelete.isPending || bulkExport.isPending;

  React.useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search), 300);
    return () => clearTimeout(timer);
  }, [search]);

  const { data: projects, isLoading, isError, error } = useProjects({
    status: statusFilter !== "all" ? statusFilter : undefined,
    search: debouncedSearch || undefined,
  });

  // Client-side type filter + sort (the API may not support type filtering)
  const filteredProjects = React.useMemo(() => {
    if (!projects) return [];
    const filtered = projects.filter((p: Project) => {
      const matchesType = typeFilter === "all" || p.type === typeFilter;
      return matchesType;
    });
    const sorted = [...filtered];
    switch (sortBy) {
      case "title_asc":
        sorted.sort((a, b) => a.title.localeCompare(b.title));
        break;
      case "title_desc":
        sorted.sort((a, b) => b.title.localeCompare(a.title));
        break;
      case "created_desc":
        sorted.sort(
          (a, b) =>
            new Date(b.created_at).getTime() - new Date(a.created_at).getTime(),
        );
        break;
      case "updated_desc":
      default:
        sorted.sort(
          (a, b) =>
            new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime(),
        );
    }
    return sorted;
  }, [projects, typeFilter, sortBy]);

  // Only ids still on screen count as selected (filters may hide some).
  const selectedIds = React.useMemo(
    () => filteredProjects.filter((p: Project) => selected.has(p.id)).map((p: Project) => p.id),
    [filteredProjects, selected],
  );

  const toggleSelected = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };
  const selectAll = () => setSelected(new Set(filteredProjects.map((p: Project) => p.id)));
  const clearSelection = () => setSelected(new Set());

  const runBulk = async (run: () => Promise<BulkResult>) => {
    try {
      const result = await run();
      setNotice({ kind: "result", result });
      // Keep the failures selected so they can be retried; drop the rest.
      setSelected(new Set(result.results.filter((r) => !r.ok).map((r) => r.project_id)));
    } catch (err) {
      setNotice({ kind: "error", message: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleBulkStatus = async (status: string) => {
    setBulkStatusValue("");
    if (!status || selectedIds.length === 0) return;
    await runBulk(() =>
      bulkStatus.mutateAsync({ project_ids: selectedIds, status: status as Project["status"] }),
    );
  };

  const handleBulkTags = async () => {
    const add = splitTags(tagsToAdd);
    const remove = splitTags(tagsToRemove);
    if (add.length === 0 && remove.length === 0) {
      setTagError(tb("tagDialog.empty"));
      return;
    }
    setTagDialogOpen(false);
    setTagsToAdd("");
    setTagsToRemove("");
    setTagError(null);
    await runBulk(() => bulkTags.mutateAsync({ project_ids: selectedIds, add, remove }));
  };

  const handleBulkDelete = async () => {
    setBulkDeleteOpen(false);
    await runBulk(() => bulkDelete.mutateAsync({ project_ids: selectedIds }));
  };

  const handleBulkExport = async (format: BulkExportFormat) => {
    try {
      const out = await bulkExport.mutateAsync({ project_ids: selectedIds, format });
      setNotice({ kind: "export", ...out });
    } catch (err) {
      setNotice({ kind: "error", message: err instanceof Error ? err.message : String(err) });
    }
  };

  const titleOf = (id: string) =>
    (projects ?? []).find((p: Project) => p.id === id)?.title ?? id;

  const handleDeleteConfirm = async () => {
    if (!deleteTarget) return;
    setIsDeleting(true);
    try {
      await deleteProject.mutateAsync(deleteTarget.id);
    } finally {
      setIsDeleting(false);
      setDeleteTarget(null);
    }
  };

  const handleArchiveConfirm = async () => {
    if (!archiveTarget) return;
    setIsArchiving(true);
    try {
      await updateProject.mutateAsync({
        id: archiveTarget.id,
        data: { status: "archived" },
      });
    } finally {
      setIsArchiving(false);
      setArchiveTarget(null);
    }
  };

  return (
    <div className="space-y-4 sm:space-y-6 px-4 sm:px-6 lg:px-0">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="text-xl sm:text-2xl font-bold tracking-tight">{t("title")}</h1>
          <p className="text-sm sm:text-base text-muted-foreground">
            {t("subtitle")}
          </p>
        </div>
        <Button asChild aria-label="Create a new project" className="w-full sm:w-auto">
          <Link href="/projects/new">
            <Plus className="mr-2 h-4 w-4" /> {t("newProject")}
          </Link>
        </Button>
      </div>

      {/* Filters -- shared FilterBar per Phase 1.2 + inline type filter */}
      <div className="flex flex-col sm:flex-row gap-3">
        <div className="flex-1">
          <FilterBar
            searchPlaceholder={t("searchPlaceholder")}
            onSearch={setSearch}
            statusOptions={[
              { label: t("filters.allStatus"), value: "all" },
              { label: t("filters.draft"), value: "draft" },
              { label: t("filters.active"), value: "active" },
              { label: t("filters.archived"), value: "archived" },
            ]}
            onStatusChange={setStatusFilter}
            initialStatus={statusFilter}
            onSortChange={setSortBy}
            initialSort={sortBy}
          />
        </div>
        <Select value={typeFilter} onValueChange={setTypeFilter}>
          <SelectTrigger className="w-full sm:w-[140px]" aria-label="Filter by project type">
            <SelectValue placeholder={t("filters.type")} />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">{t("filters.allTypes")}</SelectItem>
            <SelectItem value="book">{t("filters.book")}</SelectItem>
            <SelectItem value="series">{t("filters.series")}</SelectItem>
            <SelectItem value="course">{t("filters.course")}</SelectItem>
          </SelectContent>
        </Select>
      </div>

      {/* Bulk actions (P-26) */}
      <BulkActionsToolbar
        selectedCount={selectedIds.length}
        totalCount={filteredProjects.length}
        onSelectAll={selectAll}
        onClearSelection={clearSelection}
        busy={bulkBusy}
        actions={[
          {
            key: "tag",
            label: tb("actions.tag"),
            icon: Tag,
            onClick: () => setTagDialogOpen(true),
          },
          {
            key: "export-csv",
            label: tb("actions.exportCsv"),
            icon: Download,
            onClick: () => handleBulkExport("csv"),
          },
          {
            key: "export-json",
            label: tb("actions.exportJson"),
            icon: FileJson,
            onClick: () => handleBulkExport("json"),
          },
          {
            key: "delete",
            label: tb("actions.delete"),
            icon: Trash2,
            variant: "destructive",
            onClick: () => setBulkDeleteOpen(true),
          },
        ]}
      >
        <select
          aria-label={tb("actions.status")}
          className="h-9 rounded-md border bg-background px-2 text-sm"
          value={bulkStatusValue}
          disabled={bulkBusy}
          onChange={(e) => handleBulkStatus(e.target.value)}
        >
          <option value="">{tb("actions.statusPlaceholder")}</option>
          {BULK_STATUSES.map((status) => (
            <option key={status} value={status}>
              {tb(`status.${status}`)}
            </option>
          ))}
        </select>
      </BulkActionsToolbar>

      {notice && (
        <Card role="status" data-testid="bulk-notice">
          <CardContent className="flex items-start justify-between gap-3 py-3 text-sm">
            <div className="space-y-1">
              {notice.kind === "result" && (
                <>
                  <p className="font-medium">
                    {tb("result.summary", {
                      succeeded: notice.result.succeeded,
                      requested: notice.result.requested,
                    })}
                  </p>
                  {notice.result.failed > 0 && (
                    <>
                      <p>{tb("result.failedSome", { failed: notice.result.failed })}</p>
                      <ul className="list-disc pl-5 text-muted-foreground">
                        {notice.result.results
                          .filter((r) => !r.ok)
                          .map((r) => (
                            <li key={r.project_id}>
                              {titleOf(r.project_id)}:{" "}
                              {r.code === "forbidden" || r.code === "not_found"
                                ? tb(`result.${r.code}`)
                                : r.message ?? r.code}
                            </li>
                          ))}
                      </ul>
                    </>
                  )}
                </>
              )}
              {notice.kind === "export" && (
                <p>
                  {notice.exported !== null && notice.failed !== null
                    ? tb("result.exportedCounts", {
                        filename: notice.filename,
                        exported: notice.exported,
                        failed: notice.failed,
                      })
                    : tb("result.exported", { filename: notice.filename })}
                </p>
              )}
              {notice.kind === "error" && (
                <p className="text-destructive">{tb("result.error", { message: notice.message })}</p>
              )}
            </div>
            <Button variant="ghost" size="sm" onClick={() => setNotice(null)}>
              {tb("result.dismiss")}
            </Button>
          </CardContent>
        </Card>
      )}

      {/* Error State */}
      {isError && (
        <Card className="border-destructive">
          <CardContent className="flex items-center gap-3 py-6">
            <AlertCircle className="h-5 w-5 text-destructive" />
            <div>
              <p className="font-medium text-destructive">
                {t("error.title")}
              </p>
              <p className="text-sm text-muted-foreground">
                {error?.message || t("error.fallback")}
              </p>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Loading State */}
      {isLoading && (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
          {Array.from({ length: 6 }).map((_, i) => (
            <ProjectCardSkeleton key={i} />
          ))}
        </div>
      )}

      {/* Empty State */}
      {!isLoading && !isError && filteredProjects.length === 0 && (
        <EmptyState
          icon={FolderOpen}
          title={t("empty.title")}
          description={t("empty.description")}
          actionLabel={t("empty.action")}
          onAction={() => router.push("/projects/new")}
        />
      )}

      {/* Projects Grid */}
      {!isLoading && !isError && filteredProjects.length > 0 && (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
          {filteredProjects.map((project: Project) => (
            <Card
              key={project.id}
              className="hover:shadow-md transition-shadow h-full"
            >
              <CardHeader className="pb-3">
                <div className="flex items-start justify-between gap-2">
                  <Checkbox
                    className="mt-0.5"
                    checked={selected.has(project.id)}
                    onCheckedChange={() => toggleSelected(project.id)}
                    aria-label={tb("select.project", { title: project.title })}
                  />
                  <Link
                    href={`/projects/${project.id}`}
                    className="flex-1 min-w-0"
                    aria-label={`Open project ${project.title}`}
                  >
                    <CardTitle className="text-sm sm:text-base hover:underline cursor-pointer">
                      {project.title}
                    </CardTitle>
                  </Link>
                  <div className="flex items-center gap-1 sm:gap-2 shrink-0">
                    <Badge variant={badgeVariant(project.status)} className="text-[10px] sm:text-xs">
                      {project.status}
                    </Badge>
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <Button
                          variant="ghost"
                          size="icon"
                          className="h-7 w-7 sm:h-8 sm:w-8"
                          aria-label={`Actions for project ${project.title}`}
                          onClick={(e) => e.stopPropagation()}
                        >
                          <MoreHorizontal className="h-3.5 w-3.5 sm:h-4 sm:w-4" />
                        </Button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        <DropdownMenuItem
                          onClick={() => router.push(`/projects/${project.id}`)}
                          aria-label={`Open project ${project.title}`}
                        >
                          <FolderOpen className="mr-2 h-4 w-4" />
                          {t("actions.open")}
                        </DropdownMenuItem>
                        {project.status !== "archived" && (
                          <>
                            <DropdownMenuSeparator />
                            <DropdownMenuItem
                              onClick={() => setArchiveTarget(project)}
                              aria-label={`Archive project ${project.title}`}
                            >
                              <Archive className="mr-2 h-4 w-4" />
                              {t("actions.archive")}
                            </DropdownMenuItem>
                          </>
                        )}
                        <DropdownMenuSeparator />
                        <DropdownMenuItem
                          onClick={() => setDeleteTarget(project)}
                          className="text-destructive focus:text-destructive"
                          aria-label={`Delete project ${project.title}`}
                        >
                          <Trash2 className="mr-2 h-4 w-4" />
                          {t("actions.delete")}
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </div>
                </div>
                <CardDescription className="capitalize text-xs sm:text-sm">
                  {project.type}
                </CardDescription>
                {(project.tags?.length ?? 0) > 0 && (
                  <div className="flex flex-wrap gap-1 pt-1">
                    {project.tags?.map((tag) => (
                      <Badge key={tag} variant="outline" className="text-[10px]">
                        {tag}
                      </Badge>
                    ))}
                  </div>
                )}
              </CardHeader>
              <CardContent>
                <Link
                  href={`/projects/${project.id}`}
                  className="block cursor-pointer"
                  aria-label={`View details for project ${project.title}`}
                >
                  <div className="flex items-center justify-between text-xs sm:text-sm text-muted-foreground">
                    <span>
                      {project.books?.length ?? 0}{" "}
                      {(project.books?.length ?? 0) === 1 ? t("stats.book") : t("stats.books")}
                    </span>
                    <span className="text-[10px] sm:text-xs">
                      {t("stats.updated")}{" "}
                      {new Date(project.updated_at).toLocaleDateString()}
                    </span>
                  </div>
                </Link>
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      {/* Delete Confirmation Dialog */}
      <ConfirmDialog
        open={!!deleteTarget}
        onOpenChange={(open) => {
          if (!open) setDeleteTarget(null);
        }}
        onConfirm={handleDeleteConfirm}
        title={t("deleteDialog.title")}
        description={
          deleteTarget
            ? t("deleteDialog.description", { title: deleteTarget.title })
            : ""
        }
        confirmText={t("deleteDialog.confirm")}
        cancelText={t("deleteDialog.cancel")}
        variant="destructive"
        loading={isDeleting}
      />

      {/* Bulk delete confirmation */}
      <ConfirmDialog
        open={bulkDeleteOpen}
        onOpenChange={setBulkDeleteOpen}
        onConfirm={handleBulkDelete}
        title={tb("deleteDialog.title", { count: selectedIds.length })}
        description={tb("deleteDialog.description")}
        confirmText={tb("deleteDialog.confirm")}
        cancelText={tb("deleteDialog.cancel")}
        variant="destructive"
        loading={bulkDelete.isPending}
      />

      {/* Bulk tag dialog */}
      <Dialog open={tagDialogOpen} onOpenChange={setTagDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{tb("tagDialog.title", { count: selectedIds.length })}</DialogTitle>
            <DialogDescription>{tb("tagDialog.description")}</DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1">
              <Label htmlFor="bulk-tags-add">{tb("tagDialog.add")}</Label>
              <Input
                id="bulk-tags-add"
                value={tagsToAdd}
                placeholder={tb("tagDialog.addPlaceholder")}
                onChange={(e) => setTagsToAdd(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="bulk-tags-remove">{tb("tagDialog.remove")}</Label>
              <Input
                id="bulk-tags-remove"
                value={tagsToRemove}
                placeholder={tb("tagDialog.removePlaceholder")}
                onChange={(e) => setTagsToRemove(e.target.value)}
              />
            </div>
            {tagError && <p className="text-sm text-destructive">{tagError}</p>}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setTagDialogOpen(false)}>
              {tb("tagDialog.cancel")}
            </Button>
            <Button onClick={handleBulkTags}>{tb("tagDialog.apply")}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Archive Confirmation Dialog */}
      <ConfirmDialog
        open={!!archiveTarget}
        onOpenChange={(open) => {
          if (!open) setArchiveTarget(null);
        }}
        onConfirm={handleArchiveConfirm}
        title={t("archiveDialog.title")}
        description={
          archiveTarget
            ? t("archiveDialog.description", { title: archiveTarget.title })
            : ""
        }
        confirmText={t("archiveDialog.confirm")}
        cancelText={t("archiveDialog.cancel")}
        variant="default"
        loading={isArchiving}
      />
    </div>
  );
}
