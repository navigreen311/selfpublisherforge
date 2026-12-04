/**
 * KDP pre-flight: turn an export request into the body of
 * POST /api/v1/publishing/validate, so the KDP rules run before a file is made.
 *
 * What is known exactly comes from the request (format, trim size, TOC, the
 * chapter text). What can only be estimated before the file exists is said to
 * be an estimate: the print page count (words / WORDS_PER_PAGE) and the ebook
 * size (the UTF-8 size of the text). The margins are the ones the PDF
 * generator uses with its default template.
 */

import type { ExportRequest, FullValidationRequest } from "./types";

export const WORDS_PER_PAGE = 250;

/** Margins (inches) the backend PDF generator applies with the default template. */
export const GENERATOR_MARGINS = {
  inside: 1.0,
  outside: 0.75,
  top: 0.75,
  bottom: 0.75,
} as const;

export interface PreflightContext {
  bookTitle?: string;
  description?: string;
  keywords?: string[];
}

export interface PreflightEstimates {
  pageCount: number;
  fileSizeBytes: number;
}

const CONTENT_SAMPLE_CHARS = 5000;

/** UTF-8 byte length (no TextEncoder: jsdom does not always provide one). */
function utf8Length(text: string): number {
  let bytes = 0;
  for (const ch of text) {
    const code = ch.codePointAt(0) ?? 0;
    bytes += code < 0x80 ? 1 : code < 0x800 ? 2 : code < 0x10000 ? 3 : 4;
  }
  return bytes;
}

function allText(request: ExportRequest): string {
  return request.chapters.map((ch) => `${ch.title}\n${ch.content}`).join("\n\n");
}

export function estimatePreflight(request: ExportRequest): PreflightEstimates {
  const text = allText(request);
  const words = text.split(/\s+/).filter(Boolean).length;
  const pages = Math.max(1, Math.ceil(words / WORDS_PER_PAGE));
  return {
    // KDP print interiors have an even page count.
    pageCount: pages % 2 === 0 ? pages : pages + 1,
    fileSizeBytes: utf8Length(text),
  };
}

export function buildPreflightRequest(
  request: ExportRequest,
  context: PreflightContext = {},
): FullValidationRequest {
  const text = allText(request);
  const { pageCount, fileSizeBytes } = estimatePreflight(request);
  const includeToc = request.include_toc ?? true;
  const body: FullValidationRequest = {
    compliance_scan: {
      title: context.bookTitle ?? "",
      description: context.description ?? "",
      keywords: context.keywords ?? [],
      content_sample: text.slice(0, CONTENT_SAMPLE_CHARS),
    },
  };

  if (request.format === "pdf") {
    body.print_validation = {
      trim_size: request.trim_size ?? "6x9",
      page_count: pageCount,
      inside_margin: GENERATOR_MARGINS.inside,
      outside_margin: GENERATOR_MARGINS.outside,
      top_margin: GENERATOR_MARGINS.top,
      bottom_margin: GENERATOR_MARGINS.bottom,
      fonts_embedded: true,
    };
  } else {
    body.ebook_validation = {
      has_ncx_toc: includeToc,
      has_html_toc: includeToc,
      has_javascript: /<script\b/i.test(text),
      has_external_resources: /\b(?:src|href)=["']https?:/i.test(text),
      file_size_bytes: fileSizeBytes,
    };
  }
  return body;
}
