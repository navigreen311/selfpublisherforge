"use client";

import { useDownloadExport, useExportStatus } from "../hooks";
import type { ExportResponse } from "../types";

interface ExportJobStatusProps {
  job: ExportResponse;
}

/**
 * Where an export stands: polls the job while it is queued or running, then
 * offers the download (a short-lived signed link) or shows why it failed.
 */
export function ExportJobStatus({ job }: ExportJobStatusProps) {
  const inFlight = job.status === "pending" || job.status === "processing";
  const { data: live } = useExportStatus(inFlight ? job.id : null);
  const download = useDownloadExport();
  const current = live ?? job;
  const format = current.format.toUpperCase();

  if (current.status === "completed") {
    return (
      <div className="rounded-lg border border-green-200 bg-green-50 p-5" role="status">
        <h3 className="font-semibold text-green-800">{format} ready</h3>
        {current.file_size_bytes != null && (
          <p className="text-sm text-green-700">Size: {(current.file_size_bytes / 1024).toFixed(1)} KB</p>
        )}
        <button
          type="button"
          onClick={() => download.mutate(current.id)}
          disabled={download.isPending}
          className="mt-3 rounded-md bg-green-700 px-4 py-2 text-sm font-medium text-white hover:bg-green-800 disabled:opacity-50"
        >
          {download.isPending ? "Preparing link..." : `Download ${format}`}
        </button>
      </div>
    );
  }

  if (current.status === "failed") {
    return (
      <div className="rounded-lg border border-red-200 bg-red-50 p-5" role="alert">
        <h3 className="font-semibold text-red-800">{format} export failed</h3>
        <p className="mt-1 text-sm text-red-700">{current.error || current.message}</p>
      </div>
    );
  }

  return (
    <div className="rounded-lg border border-indigo-200 bg-indigo-50 p-5" role="status">
      <h3 className="font-semibold text-indigo-800">
        {format} export {current.status === "processing" ? "in progress" : "queued"}
      </h3>
      <p className="mt-1 text-sm text-indigo-700">This updates by itself when the file is ready.</p>
    </div>
  );
}
