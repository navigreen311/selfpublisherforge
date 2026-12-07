"use client";

import * as React from "react";
import { AlertCircle, Globe, Pencil, Plus, Star, Trash2, UserRound } from "lucide-react";
import { useTranslations } from "@/hooks/use-translations";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { EmptyState } from "@/components/shared/empty-state";
import {
  penNameInUseProjects,
  useCreatePenName,
  useDeletePenName,
  usePenNameAnalytics,
  usePenNames,
  useSetDefaultPenName,
  useUpdatePenName,
  type PenName,
  type PenNameAnalytics,
  type PenNameInUseProject,
} from "@/modules/pen-names/hooks";

interface FormState {
  name: string;
  bio: string;
  photo_url: string;
  website: string;
  is_default: boolean;
}

const EMPTY_FORM: FormState = { name: "", bio: "", photo_url: "", website: "", is_default: false };

function errorMessage(err: unknown): string {
  const body = (err as { response?: { data?: { error?: { message?: string }; detail?: unknown } } })?.response
    ?.data;
  if (body?.error?.message) return body.error.message;
  if (Array.isArray(body?.detail)) {
    return (body.detail as { msg?: string }[]).map((d) => d.msg).filter(Boolean).join("; ");
  }
  return err instanceof Error ? err.message : String(err);
}

export default function PenNamesPage() {
  const t = useTranslations("pen-names");
  const { data, isLoading, isError, error } = usePenNames();
  const { data: analytics } = usePenNameAnalytics();
  const createPenName = useCreatePenName();
  const updatePenName = useUpdatePenName();
  const setDefault = useSetDefaultPenName();
  const deletePenName = useDeletePenName();

  const [formOpen, setFormOpen] = React.useState(false);
  const [editing, setEditing] = React.useState<PenName | null>(null);
  const [form, setForm] = React.useState<FormState>(EMPTY_FORM);
  const [formError, setFormError] = React.useState<string | null>(null);

  const [deleteTarget, setDeleteTarget] = React.useState<PenName | null>(null);
  const [blockingProjects, setBlockingProjects] = React.useState<PenNameInUseProject[] | null>(null);
  const [reassignTo, setReassignTo] = React.useState("");
  const [deleteError, setDeleteError] = React.useState<string | null>(null);

  const penNames = data?.pen_names ?? [];
  const statsById = React.useMemo(() => {
    const map = new Map<string, PenNameAnalytics>();
    for (const item of analytics?.items ?? []) map.set(item.pen_name_id, item);
    return map;
  }, [analytics]);

  const openCreate = () => {
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormError(null);
    setFormOpen(true);
  };

  const openEdit = (pen: PenName) => {
    setEditing(pen);
    setForm({
      name: pen.name,
      bio: pen.bio ?? "",
      photo_url: pen.photo_url ?? "",
      website: pen.website ?? "",
      is_default: pen.is_default,
    });
    setFormError(null);
    setFormOpen(true);
  };

  const submitForm = async () => {
    if (!form.name.trim()) {
      setFormError(t("form.nameRequired"));
      return;
    }
    const payload = {
      name: form.name.trim(),
      bio: form.bio.trim() || null,
      photo_url: form.photo_url.trim(),
      website: form.website.trim(),
      is_default: form.is_default,
    };
    try {
      if (editing) {
        await updatePenName.mutateAsync({ id: editing.id, data: payload });
      } else {
        await createPenName.mutateAsync(payload);
      }
      setFormOpen(false);
    } catch (err) {
      setFormError(errorMessage(err));
    }
  };

  const openDelete = (pen: PenName) => {
    setDeleteTarget(pen);
    setBlockingProjects(null);
    setReassignTo("");
    setDeleteError(null);
  };

  const closeDelete = () => {
    setDeleteTarget(null);
    setBlockingProjects(null);
  };

  const confirmDelete = async (mode: "plain" | "reassign" | "unassign") => {
    if (!deleteTarget) return;
    setDeleteError(null);
    try {
      await deletePenName.mutateAsync({
        id: deleteTarget.id,
        reassignTo: mode === "reassign" ? reassignTo : undefined,
        unassign: mode === "unassign",
      });
      closeDelete();
    } catch (err) {
      const blocking = penNameInUseProjects(err);
      if (blocking) setBlockingProjects(blocking);
      else setDeleteError(errorMessage(err));
    }
  };

  const reassignOptions = penNames.filter((p) => p.id !== deleteTarget?.id);

  return (
    <div className="space-y-4 sm:space-y-6 px-4 sm:px-6 lg:px-0">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="text-xl sm:text-2xl font-bold tracking-tight">{t("title")}</h1>
          <p className="text-sm sm:text-base text-muted-foreground">{t("subtitle")}</p>
        </div>
        <Button onClick={openCreate} className="w-full sm:w-auto">
          <Plus className="mr-2 h-4 w-4" /> {t("new")}
        </Button>
      </div>

      {isError && (
        <Card className="border-destructive">
          <CardContent className="flex items-center gap-3 py-6">
            <AlertCircle className="h-5 w-5 text-destructive" />
            <div>
              <p className="font-medium text-destructive">{t("error.title")}</p>
              <p className="text-sm text-muted-foreground">{error?.message || t("error.fallback")}</p>
            </div>
          </CardContent>
        </Card>
      )}

      {isLoading && (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4" data-testid="pen-names-loading">
          {Array.from({ length: 3 }).map((_, i) => (
            <Skeleton key={i} className="h-40 w-full" />
          ))}
        </div>
      )}

      {!isLoading && !isError && penNames.length === 0 && (
        <EmptyState
          icon={UserRound}
          title={t("empty.title")}
          description={t("empty.description")}
          actionLabel={t("empty.action")}
          onAction={openCreate}
        />
      )}

      {!isLoading && !isError && penNames.length > 0 && (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
          {penNames.map((pen) => {
            const stats = statsById.get(pen.id);
            return (
              <Card key={pen.id} data-testid={`pen-name-${pen.id}`}>
                <CardHeader className="pb-3">
                  <div className="flex items-start gap-3">
                    {pen.photo_url ? (
                      // eslint-disable-next-line @next/next/no-img-element -- arbitrary author-supplied host
                      <img
                        src={pen.photo_url}
                        alt={t("card.photoAlt", { name: pen.name })}
                        className="h-12 w-12 rounded-full object-cover"
                        referrerPolicy="no-referrer"
                      />
                    ) : (
                      <div className="flex h-12 w-12 items-center justify-center rounded-full bg-muted">
                        <UserRound className="h-6 w-6 text-muted-foreground" />
                      </div>
                    )}
                    <div className="min-w-0 flex-1">
                      <CardTitle className="text-base flex items-center gap-2">
                        <span className="truncate">{pen.name}</span>
                        {pen.is_default && <Badge>{t("card.default")}</Badge>}
                      </CardTitle>
                      {pen.website && (
                        <CardDescription>
                          <a
                            href={pen.website}
                            target="_blank"
                            rel="noopener noreferrer nofollow"
                            className="inline-flex items-center gap-1 hover:underline"
                          >
                            <Globe className="h-3 w-3" /> {pen.website}
                          </a>
                        </CardDescription>
                      )}
                    </div>
                  </div>
                </CardHeader>
                <CardContent className="space-y-3">
                  {pen.bio && <p className="text-sm text-muted-foreground line-clamp-3">{pen.bio}</p>}
                  <dl className="grid grid-cols-3 gap-2 text-xs">
                    <div>
                      <dt className="text-muted-foreground">{t("card.projects")}</dt>
                      <dd className="font-medium">{stats?.project_count ?? pen.project_count}</dd>
                    </div>
                    <div>
                      <dt className="text-muted-foreground">{t("card.books")}</dt>
                      <dd className="font-medium">{stats ? stats.book_count : "—"}</dd>
                    </div>
                    <div>
                      <dt className="text-muted-foreground">{t("card.revenue")}</dt>
                      <dd className="font-medium">
                        {!stats
                          ? "—"
                          : stats.revenue.length === 0
                            ? t("card.noRevenue")
                            : stats.revenue.map((r) => (
                                <span key={r.currency} className="block">
                                  {r.net_revenue} {r.currency}
                                </span>
                              ))}
                      </dd>
                    </div>
                  </dl>
                  <div className="flex flex-wrap gap-2">
                    <Button size="sm" variant="outline" onClick={() => openEdit(pen)} aria-label={t("actions.editNamed", { name: pen.name })}>
                      <Pencil className="mr-1.5 h-3.5 w-3.5" /> {t("actions.edit")}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => setDefault.mutate(pen.is_default ? null : pen.id)}
                      disabled={setDefault.isPending}
                    >
                      <Star className="mr-1.5 h-3.5 w-3.5" />
                      {pen.is_default ? t("actions.unsetDefault") : t("actions.makeDefault")}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      className="text-destructive"
                      onClick={() => openDelete(pen)}
                      aria-label={t("actions.deleteNamed", { name: pen.name })}
                    >
                      <Trash2 className="mr-1.5 h-3.5 w-3.5" /> {t("actions.delete")}
                    </Button>
                  </div>
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}

      {analytics?.revenue_basis && penNames.length > 0 && (
        <p className="text-xs text-muted-foreground" data-testid="revenue-basis">
          {t("revenueBasis", { basis: analytics.revenue_basis })}
        </p>
      )}

      {/* Create / edit */}
      <Dialog open={formOpen} onOpenChange={setFormOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{editing ? t("form.editTitle") : t("form.createTitle")}</DialogTitle>
            <DialogDescription>{t("form.description")}</DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1">
              <Label htmlFor="pen-name-name">{t("form.name")}</Label>
              <Input
                id="pen-name-name"
                value={form.name}
                maxLength={255}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="pen-name-bio">{t("form.bio")}</Label>
              <Textarea
                id="pen-name-bio"
                value={form.bio}
                rows={4}
                onChange={(e) => setForm({ ...form, bio: e.target.value })}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="pen-name-photo">{t("form.photoUrl")}</Label>
              <Input
                id="pen-name-photo"
                type="url"
                value={form.photo_url}
                placeholder="https://"
                onChange={(e) => setForm({ ...form, photo_url: e.target.value })}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="pen-name-website">{t("form.website")}</Label>
              <Input
                id="pen-name-website"
                type="url"
                value={form.website}
                placeholder="https://"
                onChange={(e) => setForm({ ...form, website: e.target.value })}
              />
            </div>
            <div className="flex items-center gap-2">
              <Checkbox
                id="pen-name-default"
                checked={form.is_default}
                onCheckedChange={(checked) => setForm({ ...form, is_default: checked === true })}
              />
              <Label htmlFor="pen-name-default">{t("form.isDefault")}</Label>
            </div>
            {formError && (
              <p className="text-sm text-destructive" role="alert">
                {formError}
              </p>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setFormOpen(false)}>
              {t("form.cancel")}
            </Button>
            <Button onClick={submitForm} disabled={createPenName.isPending || updatePenName.isPending}>
              {t("form.save")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Delete, with the explicit choice when projects use the pen name */}
      <Dialog open={!!deleteTarget} onOpenChange={(open) => !open && closeDelete()}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("delete.title", { name: deleteTarget?.name ?? "" })}</DialogTitle>
            <DialogDescription>
              {blockingProjects ? t("delete.inUse", { count: blockingProjects.length }) : t("delete.description")}
            </DialogDescription>
          </DialogHeader>
          {blockingProjects && (
            <div className="space-y-3">
              <ul className="list-disc pl-5 text-sm" data-testid="blocking-projects">
                {blockingProjects.map((p) => (
                  <li key={p.project_id}>{p.title}</li>
                ))}
              </ul>
              <div className="space-y-1">
                <Label htmlFor="pen-name-reassign">{t("delete.reassignLabel")}</Label>
                <select
                  id="pen-name-reassign"
                  className="h-9 w-full rounded-md border bg-background px-2 text-sm"
                  value={reassignTo}
                  onChange={(e) => setReassignTo(e.target.value)}
                >
                  <option value="">{t("delete.reassignPlaceholder")}</option>
                  {reassignOptions.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </div>
            </div>
          )}
          {deleteError && (
            <p className="text-sm text-destructive" role="alert">
              {deleteError}
            </p>
          )}
          <DialogFooter className="gap-2">
            <Button variant="outline" onClick={closeDelete}>
              {t("delete.cancel")}
            </Button>
            {blockingProjects ? (
              <>
                <Button variant="outline" onClick={() => confirmDelete("unassign")} disabled={deletePenName.isPending}>
                  {t("delete.unassign")}
                </Button>
                <Button
                  variant="destructive"
                  onClick={() => confirmDelete("reassign")}
                  disabled={!reassignTo || deletePenName.isPending}
                >
                  {t("delete.reassign")}
                </Button>
              </>
            ) : (
              <Button variant="destructive" onClick={() => confirmDelete("plain")} disabled={deletePenName.isPending}>
                {t("delete.confirm")}
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
