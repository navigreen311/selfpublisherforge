import { buildPreflightRequest, estimatePreflight, GENERATOR_MARGINS } from "../preflight";
import type { ExportRequest } from "../types";

const words = (n: number) => Array.from({ length: n }, () => "word").join(" ");

const base: ExportRequest = {
  book_id: "book-1",
  format: "epub",
  chapters: [{ title: "One", content: words(498), order: 1 }],
  include_toc: true,
};

describe("KDP pre-flight request", () => {
  it("validates an EPUB as an ebook, with the compliance scan", () => {
    const body = buildPreflightRequest(base, { bookTitle: "My Book" });
    expect(body.ebook_validation).toEqual(
      expect.objectContaining({ has_ncx_toc: true, has_html_toc: true, has_javascript: false }),
    );
    expect(body.ebook_validation?.file_size_bytes).toBeGreaterThan(0);
    expect(body.print_validation).toBeUndefined();
    expect(body.compliance_scan?.title).toBe("My Book");
    expect(body.compliance_scan?.content_sample).toContain("word");
  });

  it("validates a PDF as print, with the generator's margins and an even page estimate", () => {
    const body = buildPreflightRequest({ ...base, format: "pdf", trim_size: "5x8" });
    expect(body.ebook_validation).toBeUndefined();
    expect(body.print_validation).toEqual(
      expect.objectContaining({
        trim_size: "5x8",
        inside_margin: GENERATOR_MARGINS.inside,
        outside_margin: GENERATOR_MARGINS.outside,
      }),
    );
    // 499 words (title + 498) / 250 = 2 pages -> already even
    expect(body.print_validation?.page_count).toBe(2);
    expect(estimatePreflight({ ...base, chapters: [{ title: "x", content: words(600), order: 1 }] }).pageCount).toBe(4);
  });

  it("flags scripts and external resources in the text", () => {
    const body = buildPreflightRequest({
      ...base,
      include_toc: false,
      chapters: [{ title: "x", content: '<script>x</script><img src="https://e.com/a.png">', order: 1 }],
    });
    expect(body.ebook_validation).toEqual(
      expect.objectContaining({ has_javascript: true, has_external_resources: true, has_ncx_toc: false }),
    );
  });

  it("counts UTF-8 bytes, not characters", () => {
    expect(estimatePreflight({ ...base, chapters: [{ title: "", content: "é", order: 1 }] }).fileSizeBytes).toBe(3);
  });
});
