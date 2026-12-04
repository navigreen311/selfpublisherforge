"use client";

import type { FullValidationResponse, Severity, ValidationStatus } from "../types";
import { WORDS_PER_PAGE } from "../preflight";

const STATUS_STYLE: Record<ValidationStatus, { label: string; className: string }> = {
  passed: { label: "Passed", className: "border-green-200 bg-green-50 text-green-800" },
  warnings: { label: "Passed with warnings", className: "border-amber-200 bg-amber-50 text-amber-800" },
  failed: { label: "Failed", className: "border-red-200 bg-red-50 text-red-800" },
  pending: { label: "Pending", className: "border-gray-200 bg-gray-50 text-gray-700" },
};

const SEVERITY_LABEL: Record<Severity, string> = { error: "Error", warning: "Warning", info: "Info" };

interface PreflightReportProps {
  report: FullValidationResponse;
}

/** The result of the KDP pre-flight that runs before an export. */
export function PreflightReport({ report }: PreflightReportProps) {
  const style = STATUS_STYLE[report.overall_status] ?? STATUS_STYLE.pending;
  const issues = report.results.flatMap((r) =>
    r.issues.map((issue) => ({ ...issue, type: r.validation_type })),
  );

  return (
    <section
      aria-label="KDP pre-flight results"
      data-testid="preflight-report"
      className={`rounded-lg border p-4 ${style.className}`}
    >
      <div className="flex items-center justify-between">
        <h3 className="font-semibold">KDP pre-flight: {style.label}</h3>
        <span className="text-sm">
          {report.total_errors} error{report.total_errors === 1 ? "" : "s"}, {report.total_warnings} warning
          {report.total_warnings === 1 ? "" : "s"}
        </span>
      </div>
      {report.overall_status === "failed" && (
        <p className="mt-2 text-sm font-medium">Fix the errors below before exporting. Nothing was generated.</p>
      )}
      {issues.length > 0 && (
        <ul className="mt-3 space-y-1 text-sm">
          {issues.map((issue, i) => (
            <li key={`${issue.type}-${issue.rule}-${i}`}>
              <span className="font-medium">
                {SEVERITY_LABEL[issue.severity] ?? issue.severity} ({issue.type}):
              </span>{" "}
              {issue.message}
            </li>
          ))}
        </ul>
      )}
      <p className="mt-3 text-xs opacity-80">
        Checked before the file is generated: page count is estimated at {WORDS_PER_PAGE} words per page and the
        ebook size from the text alone.
      </p>
    </section>
  );
}
