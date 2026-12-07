"use client";

import { usePathname } from "next/navigation";
import Link from "next/link";
import { cn } from "@/lib/utils";

// Section links, not ARIA tabs: each section is its own page, so there is no
// tab panel for a tab to control. (As Radix tab triggers wrapped in links they
// pointed aria-controls at panels that never existed, and the inactive labels
// failed colour contrast; P-24B, found by the axe E2E check.)
const SECTIONS = [
  { href: "/admin", label: "Overview", match: (p: string) => p === "/admin" },
  { href: "/admin/users", label: "Users", match: (p: string) => p.startsWith("/admin/users") },
  { href: "/admin/organizations", label: "Organizations", match: (p: string) => p.startsWith("/admin/organizations") },
  { href: "/admin/billing", label: "Billing", match: (p: string) => p.startsWith("/admin/billing") },
] as const;

export default function AdminLayout({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() ?? "";

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-3xl font-bold text-foreground">Admin Dashboard</h1>
        <p className="text-muted-foreground mt-1">
          Manage users, organizations, and platform settings
        </p>
      </div>

      <nav aria-label="Admin sections" className="grid w-full grid-cols-4 gap-1 rounded-md bg-muted p-1">
        {SECTIONS.map((section) => {
          const active = section.match(pathname);
          return (
            <Link
              key={section.href}
              href={section.href}
              aria-current={active ? "page" : undefined}
              className={cn(
                "inline-flex items-center justify-center rounded-sm px-3 py-1.5 text-sm font-medium transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                active ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground"
              )}
            >
              {section.label}
            </Link>
          );
        })}
      </nav>

      <div>{children}</div>
    </div>
  );
}
