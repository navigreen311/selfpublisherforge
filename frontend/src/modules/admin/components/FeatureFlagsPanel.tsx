"use client";

import { useState } from "react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { useTranslations } from "@/hooks/use-translations";
import {
  useAdminOrganizations,
  useClearFlagOverride,
  useCreateFeatureFlag,
  useDeleteFeatureFlag,
  useFeatureFlags,
  useSetFlagOverride,
  useUpdateFeatureFlag,
} from "../hooks";
import type { FeatureFlag } from "../types";

const KEY_PATTERN = /^[a-z0-9][a-z0-9._-]{0,99}$/;

function OverrideEditor({ flag, orgNames }: { flag: FeatureFlag; orgNames: Record<string, string> }) {
  const t = useTranslations("admin");
  const setOverride = useSetFlagOverride();
  const clearOverride = useClearFlagOverride();
  const [orgId, setOrgId] = useState("");
  const entries = Object.entries(flag.overrides);

  return (
    <div className="mt-3 space-y-2 border-t pt-3">
      <p className="text-xs font-medium text-muted-foreground">{t("featureFlags.overrides")}</p>
      {entries.length === 0 && <p className="text-xs text-muted-foreground">{t("featureFlags.noOverrides")}</p>}
      <ul className="space-y-1">
        {entries.map(([org, enabled]) => (
          <li key={org} className="flex items-center justify-between text-sm">
            <span>
              {orgNames[org] ?? org}:{" "}
              <Badge variant={enabled ? "default" : "secondary"}>
                {enabled ? t("featureFlags.on") : t("featureFlags.off")}
              </Badge>
            </span>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => clearOverride.mutate({ key: flag.key, orgId: org })}
              disabled={clearOverride.isPending}
            >
              {t("featureFlags.clearOverride")}
            </Button>
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap items-center gap-2">
        <select
          aria-label={t("featureFlags.organization")}
          className="h-9 rounded-md border bg-background px-2 text-sm"
          value={orgId}
          onChange={(e) => setOrgId(e.target.value)}
        >
          <option value="">{t("featureFlags.chooseOrganization")}</option>
          {Object.entries(orgNames).map(([id, name]) => (
            <option key={id} value={id}>
              {name}
            </option>
          ))}
        </select>
        <Button
          size="sm"
          variant="outline"
          disabled={!orgId || setOverride.isPending}
          onClick={() => setOverride.mutate({ key: flag.key, orgId, enabled: true })}
        >
          {t("featureFlags.forceOn")}
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={!orgId || setOverride.isPending}
          onClick={() => setOverride.mutate({ key: flag.key, orgId, enabled: false })}
        >
          {t("featureFlags.forceOff")}
        </Button>
      </div>
    </div>
  );
}

/** Platform feature flags: global value, per-organization overrides, create and delete. */
export function FeatureFlagsPanel() {
  const t = useTranslations("admin");
  const { data: flags, isLoading, error } = useFeatureFlags();
  const { data: orgs } = useAdminOrganizations();
  const createFlag = useCreateFeatureFlag();
  const updateFlag = useUpdateFeatureFlag();
  const deleteFlag = useDeleteFeatureFlag();
  const [newKey, setNewKey] = useState("");
  const [newDescription, setNewDescription] = useState("");
  const [expanded, setExpanded] = useState<string | null>(null);

  const orgNames: Record<string, string> = Object.fromEntries((orgs ?? []).map((o) => [o.id, o.name]));
  const keyValid = KEY_PATTERN.test(newKey);

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("featureFlags.title")}</CardTitle>
        <p className="text-sm text-muted-foreground">{t("featureFlags.subtitle")}</p>
      </CardHeader>
      <CardContent className="space-y-4">
        {error && (
          <p role="alert" className="text-sm text-red-600">
            {t("featureFlags.failedToLoad")}
          </p>
        )}
        {isLoading && <Skeleton className="h-24 w-full" data-testid="flags-loading" />}

        {flags?.map((flag) => (
          <div key={flag.key} className="rounded-md border p-3" data-testid={`flag-${flag.key}`}>
            <div className="flex items-center justify-between gap-3">
              <div className="min-w-0">
                <p className="font-mono text-sm font-medium">{flag.key}</p>
                {flag.description && <p className="text-xs text-muted-foreground">{flag.description}</p>}
                {!flag.persisted && (
                  <p className="text-xs text-muted-foreground">{t("featureFlags.defaultNotSaved")}</p>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Switch
                  checked={flag.enabled}
                  aria-label={t("featureFlags.toggle", { key: flag.key })}
                  disabled={updateFlag.isPending}
                  onCheckedChange={(enabled: boolean) => updateFlag.mutate({ key: flag.key, enabled })}
                />
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => setExpanded(expanded === flag.key ? null : flag.key)}
                >
                  {t("featureFlags.overridesCount", { count: Object.keys(flag.overrides).length })}
                </Button>
                {flag.persisted && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => deleteFlag.mutate(flag.key)}
                    disabled={deleteFlag.isPending}
                  >
                    {t("featureFlags.delete")}
                  </Button>
                )}
              </div>
            </div>
            {expanded === flag.key && <OverrideEditor flag={flag} orgNames={orgNames} />}
          </div>
        ))}

        <form
          className="flex flex-wrap items-end gap-2 border-t pt-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (!keyValid) return;
            createFlag.mutate(
              { key: newKey, enabled: false, description: newDescription || undefined },
              {
                onSuccess: () => {
                  setNewKey("");
                  setNewDescription("");
                },
              }
            );
          }}
        >
          <Input
            aria-label={t("featureFlags.newKey")}
            placeholder={t("featureFlags.newKey")}
            value={newKey}
            onChange={(e) => setNewKey(e.target.value.trim().toLowerCase())}
            className="w-56"
          />
          <Input
            aria-label={t("featureFlags.newDescription")}
            placeholder={t("featureFlags.newDescription")}
            value={newDescription}
            onChange={(e) => setNewDescription(e.target.value)}
            className="w-72"
          />
          <Button type="submit" disabled={!keyValid || createFlag.isPending}>
            {t("featureFlags.create")}
          </Button>
          {newKey && !keyValid && <p className="w-full text-xs text-red-600">{t("featureFlags.invalidKey")}</p>}
          {createFlag.isError && (
            <p role="alert" className="w-full text-xs text-red-600">
              {t("featureFlags.createFailed")}
            </p>
          )}
        </form>
      </CardContent>
    </Card>
  );
}
