"use client";

import { useCallback, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { extractApiError } from "@/hooks/use-api";
import type {
  PublishingAccount,
  CreateAccountPayload,
  ChapterInput,
  ExportRequest,
  ExportResponse,
  StyleSettings,
  FormattingTemplate,
  PricingInfo,
  BookMetadata,
  BookMetadataUpdate,
  ListingDetail,
  Severity,
  ValidationType,
  ValidationStatus,
  ValidationIssue,
  ValidationResult,
  FullValidationResponse,
  FullValidationRequest,
  ISBN,
  CreateISBNPayload,
  UpdateISBNPayload,
  ExportDetail,
  ExportDownload,
  BookPricing,
  UpdatePricingPayload,
  RoyaltyCalculation,
  CalculateRoyaltyPayload,
  ExportHistoryEntry,
} from "./types";
import { buildPreflightRequest, type PreflightContext } from "./preflight";

export type * from "./types";

// ---------------------------------------------------------------------------
// Query Keys
// ---------------------------------------------------------------------------

export const publishingKeys = {
  all: ["publishing"] as const,
  accounts: () => [...publishingKeys.all, "accounts"] as const,
  templates: () => [...publishingKeys.all, "templates"] as const,
  listings: () => [...publishingKeys.all, "listings"] as const,
  metadata: (bookId: string) => [...publishingKeys.all, "metadata", bookId] as const,
  validation: (validationId: string) => [...publishingKeys.all, "validation", validationId] as const,
  isbns: () => [...publishingKeys.all, "isbns"] as const,
  pricing: (bookId: string) => [...publishingKeys.all, "pricing", bookId] as const,
  exports: () => [...publishingKeys.all, "exports"] as const,
  export: (exportId: string) => [...publishingKeys.all, "exports", exportId] as const,
};

// ---------------------------------------------------------------------------
// Accounts
// ---------------------------------------------------------------------------

export function usePublishingAccounts() {
  return useQuery<PublishingAccount[]>({
    queryKey: publishingKeys.accounts(),
    queryFn: async () => {
      const { data } = await api.get("/api/v1/publishing/accounts");
      return data;
    },
  });
}

export function useCreateAccount() {
  const queryClient = useQueryClient();
  return useMutation<PublishingAccount, Error, CreateAccountPayload>({
    mutationFn: async (payload) => {
      const { data } = await api.post("/api/v1/publishing/accounts", payload);
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: publishingKeys.accounts() });
    },
    onError: (error) => {
      toast.error(extractApiError(error));
    },
  });
}

export function useDeleteAccount() {
  const queryClient = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: async (accountId) => {
      await api.delete(`/api/v1/publishing/accounts/${accountId}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: publishingKeys.accounts() });
    },
    onError: (error) => {
      toast.error(extractApiError(error));
    },
  });
}

// ---------------------------------------------------------------------------
// Export
// ---------------------------------------------------------------------------

export function useExportEpub() {
  return useMutation<ExportResponse, Error, ExportRequest>({
    mutationFn: async (payload) => {
      const { data } = await api.post("/api/v1/publishing/export/epub", payload);
      return data;
    },
    onError: (error) => {
      toast.error(extractApiError(error));
    },
  });
}

export function useExportPdf() {
  return useMutation<ExportResponse, Error, ExportRequest>({
    mutationFn: async (payload) => {
      const { data } = await api.post("/api/v1/publishing/export/pdf", payload);
      return data;
    },
    onError: (error) => {
      toast.error(extractApiError(error));
    },
  });
}

// ---------------------------------------------------------------------------
// Templates
// ---------------------------------------------------------------------------

export function useFormattingTemplates() {
  return useQuery<FormattingTemplate[]>({
    queryKey: publishingKeys.templates(),
    queryFn: async () => {
      const { data } = await api.get("/api/v1/publishing/templates");
      return data;
    },
  });
}

export function useCreateTemplate() {
  const queryClient = useQueryClient();
  return useMutation<FormattingTemplate, Error, Partial<FormattingTemplate>>({
    mutationFn: async (payload) => {
      const { data } = await api.post("/api/v1/publishing/templates", payload);
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: publishingKeys.templates() });
    },
    onError: (error) => {
      toast.error(extractApiError(error));
    },
  });
}

// ---------------------------------------------------------------------------
// Metadata
// ---------------------------------------------------------------------------

export function useBookMetadata(bookId: string) {
  return useQuery<BookMetadata>({
    queryKey: publishingKeys.metadata(bookId),
    queryFn: async () => {
      const { data } = await api.get(`/api/v1/books/${bookId}/metadata`);
      return data;
    },
    enabled: !!bookId,
  });
}

export function useUpdateMetadata(bookId: string) {
  const queryClient = useQueryClient();
  return useMutation<BookMetadata, Error, BookMetadataUpdate>({
    mutationFn: async (payload) => {
      const { data } = await api.patch(`/api/v1/books/${bookId}/metadata`, payload);
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: publishingKeys.metadata(bookId) });
    },
    onError: (error) => {
      toast.error(extractApiError(error));
    },
  });
}

// ---------------------------------------------------------------------------
// Listings
// ---------------------------------------------------------------------------

export function useListings() {
  return useQuery<ListingDetail[]>({
    queryKey: publishingKeys.listings(),
    queryFn: async () => {
      const { data } = await api.get("/api/v1/publishing/listings");
      return data;
    },
  });
}

export function useSyncListing() {
  const queryClient = useQueryClient();
  return useMutation<{ listing_id: string; status: string; message: string }, Error, string>({
    mutationFn: async (listingId) => {
      const { data } = await api.post(`/api/v1/publishing/listings/${listingId}/sync`);
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: publishingKeys.listings() });
    },
    onError: (error) => {
      toast.error(extractApiError(error));
    },
  });
}

// ---------------------------------------------------------------------------
// KDP Validation
// ---------------------------------------------------------------------------

export function useRunFullValidation() {
  return useMutation<FullValidationResponse, Error, FullValidationRequest>({
    mutationFn: async (payload) => {
      const { data } = await api.post("/api/v1/publishing/validate", payload);
      return data;
    },
    onError: (error) => {
      toast.error(extractApiError(error));
    },
  });
}

export function useValidationResults(validationId: string) {
  return useQuery<FullValidationResponse>({
    queryKey: publishingKeys.validation(validationId),
    queryFn: async () => {
      const { data } = await api.get(`/api/v1/publishing/validate/${validationId}/results`);
      return data;
    },
    enabled: !!validationId,
  });
}

// ---------------------------------------------------------------------------
// ISBNs
// ---------------------------------------------------------------------------

export function useISBNs() {
  return useQuery<ISBN[]>({
    queryKey: publishingKeys.isbns(),
    queryFn: async () => {
      const { data } = await api.get("/api/v1/publishing/isbns");
      return data;
    },
  });
}

export function useCreateISBN() {
  const queryClient = useQueryClient();
  return useMutation<ISBN, Error, CreateISBNPayload>({
    mutationFn: async (payload) => {
      const { data } = await api.post("/api/v1/publishing/isbns", payload);
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: publishingKeys.isbns() });
    },
    onError: (error) => {
      toast.error(extractApiError(error));
    },
  });
}

export function useUpdateISBN() {
  const queryClient = useQueryClient();
  return useMutation<ISBN, Error, { id: string } & UpdateISBNPayload>({
    mutationFn: async ({ id, ...payload }) => {
      const { data } = await api.patch(`/api/v1/publishing/isbns/${id}`, payload);
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: publishingKeys.isbns() });
    },
    onError: (error) => {
      toast.error(extractApiError(error));
    },
  });
}

export function useDeleteISBN() {
  const queryClient = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: async (id) => {
      await api.delete(`/api/v1/publishing/isbns/${id}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: publishingKeys.isbns() });
    },
    onError: (error) => {
      toast.error(extractApiError(error));
    },
  });
}

/** Fetch an ISBN's EAN-13 barcode (PNG) and save it as a file. */
export async function downloadISBNBarcode(isbn: Pick<ISBN, "id" | "isbn">): Promise<void> {
  const { data } = await api.get(`/api/v1/publishing/isbns/${isbn.id}/barcode`, {
    responseType: "blob",
  });
  const url = URL.createObjectURL(data as Blob);
  try {
    const link = document.createElement("a");
    link.href = url;
    link.download = `isbn-${isbn.isbn}.png`;
    document.body.appendChild(link);
    link.click();
    link.remove();
  } finally {
    URL.revokeObjectURL(url);
  }
}

// ---------------------------------------------------------------------------
// Pricing
// ---------------------------------------------------------------------------

export function useBookPricing(bookId: string) {
  return useQuery<BookPricing>({
    queryKey: publishingKeys.pricing(bookId),
    queryFn: async () => {
      const { data } = await api.get(`/api/v1/publishing/pricing/${bookId}`);
      return data;
    },
    enabled: !!bookId,
  });
}

export function useUpdatePricing(bookId: string) {
  const queryClient = useQueryClient();
  return useMutation<BookPricing, Error, UpdatePricingPayload>({
    mutationFn: async (payload) => {
      const { data } = await api.patch(`/api/v1/publishing/pricing/${bookId}`, payload);
      return data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: publishingKeys.pricing(bookId) });
    },
    onError: (error) => {
      toast.error(extractApiError(error));
    },
  });
}

export function useCalculateRoyalty() {
  return useMutation<RoyaltyCalculation, Error, CalculateRoyaltyPayload>({
    mutationFn: async (payload) => {
      const { data } = await api.post("/api/v1/publishing/pricing/calculate-royalty", payload);
      return data;
    },
    onError: (error) => {
      toast.error(extractApiError(error));
    },
  });
}

// ---------------------------------------------------------------------------
// Export History
// ---------------------------------------------------------------------------

export function useExportHistory() {
  return useQuery<ExportHistoryEntry[]>({
    queryKey: publishingKeys.exports(),
    queryFn: async () => {
      const { data } = await api.get("/api/v1/publishing/exports");
      return data;
    },
  });
}

const EXPORT_IN_FLIGHT = new Set(["pending", "processing"]);

/** One export job, polled every few seconds while it is pending or processing. */
export function useExportStatus(exportId: string | null | undefined) {
  return useQuery<ExportDetail>({
    queryKey: publishingKeys.export(exportId ?? ""),
    queryFn: async () => {
      const { data } = await api.get(`/api/v1/publishing/exports/${exportId}`);
      return data;
    },
    enabled: !!exportId,
    refetchInterval: (query) => {
      const status = (query.state.data as ExportDetail | undefined)?.status;
      return status && !EXPORT_IN_FLIGHT.has(status) ? false : 3000;
    },
  });
}

/** Ask for a short-lived signed link to a completed export and open it. */
export function useDownloadExport() {
  return useMutation<ExportDownload, Error, string>({
    mutationFn: async (exportId) => {
      const { data } = await api.get(`/api/v1/publishing/exports/${exportId}/download`);
      return data;
    },
    onSuccess: (download) => {
      window.open(download.download_url, "_blank", "noopener");
    },
    onError: (error) => {
      toast.error(extractApiError(error));
    },
  });
}

// ---------------------------------------------------------------------------
// Export with KDP pre-flight
// ---------------------------------------------------------------------------

export interface PreflightedExportResult {
  preflight: FullValidationResponse;
  /** null when the pre-flight found errors and the export was not started. */
  export: ExportResponse | null;
}

/**
 * Run the KDP pre-flight (POST /publishing/validate) for an export request,
 * and only if it reports no errors, start the export. Warnings do not block.
 */
export function usePreflightedExport() {
  const queryClient = useQueryClient();
  const validate = useRunFullValidation();
  const exportEpub = useExportEpub();
  const exportPdf = useExportPdf();
  const [preflight, setPreflight] = useState<FullValidationResponse | null>(null);
  const [exportResult, setExportResult] = useState<ExportResponse | null>(null);

  const run = useCallback(
    async (payload: ExportRequest, context: PreflightContext = {}): Promise<PreflightedExportResult> => {
      setExportResult(null);
      const report = await validate.mutateAsync(buildPreflightRequest(payload, context));
      setPreflight(report);
      if (report.overall_status === "failed") {
        return { preflight: report, export: null };
      }
      const mutation = payload.format === "pdf" ? exportPdf : exportEpub;
      const result = await mutation.mutateAsync(payload);
      setExportResult(result);
      queryClient.invalidateQueries({ queryKey: publishingKeys.exports() });
      return { preflight: report, export: result };
    },
    [validate, exportEpub, exportPdf, queryClient],
  );

  return {
    run,
    preflight,
    exportResult,
    isValidating: validate.isPending,
    isExporting: exportEpub.isPending || exportPdf.isPending,
  };
}
