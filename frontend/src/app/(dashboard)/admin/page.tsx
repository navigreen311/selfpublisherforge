"use client";

import { useDetailedPlatformStats } from "@/modules/admin/hooks";
import { SystemStats } from "@/modules/admin/components/SystemStats";
import { AuditLog } from "@/modules/admin/components/AuditLog";
import { FeatureFlagsPanel } from "@/modules/admin/components/FeatureFlagsPanel";

export default function AdminOverviewPage() {
  const { data: stats, isLoading, isError, error } = useDetailedPlatformStats();

  return (
    <div className="space-y-8">
      <section>
        <h2 className="text-xl font-semibold mb-4">Platform Statistics</h2>
        <SystemStats stats={stats} isLoading={isLoading} isError={isError} error={error} />
      </section>
      <section>
        <FeatureFlagsPanel />
      </section>
      <section>
        <h2 className="text-xl font-semibold mb-4">Recent Activity</h2>
        <AuditLog />
      </section>
    </div>
  );
}
