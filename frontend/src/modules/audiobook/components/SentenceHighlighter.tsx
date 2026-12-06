"use client";

import React, { useRef, useEffect } from "react";
import { cn } from "@/lib/utils";
import type { SentenceTiming } from "../types";

interface SentenceHighlighterProps {
  sentences: SentenceTiming[];
  activeSentenceIndex: number;
  onSentenceClick: (index: number) => void;
}

export function SentenceHighlighter({
  sentences,
  activeSentenceIndex,
  onSentenceClick,
}: SentenceHighlighterProps) {
  const activeRef = useRef<HTMLSpanElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  // Auto-scroll to keep the active sentence in view
  useEffect(() => {
    if (activeRef.current && containerRef.current) {
      const container = containerRef.current;
      const active = activeRef.current;
      const containerRect = container.getBoundingClientRect();
      const activeRect = active.getBoundingClientRect();

      const isAbove = activeRect.top < containerRect.top;
      const isBelow = activeRect.bottom > containerRect.bottom;

      if (isAbove || isBelow) {
        active.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    }
  }, [activeSentenceIndex]);

  if (!sentences.length) return null;

  return (
    <div
      ref={containerRef}
      className="max-h-64 overflow-y-auto rounded-lg border bg-card p-4"
      role="region"
      aria-label="Chapter text with sentence navigation"
    >
      <p className="mb-2 text-xs font-medium text-muted-foreground">
        Click a sentence to jump to its position.
      </p>
      <div className="leading-relaxed">
        {sentences.map((sentence, index) => (
          <SentenceSpan
            key={index}
            ref={index === activeSentenceIndex ? activeRef : undefined}
            sentence={sentence}
            index={index}
            isActive={index === activeSentenceIndex}
            onClick={() => onSentenceClick(index)}
          />
        ))}
      </div>
    </div>
  );
}

interface SentenceSpanProps {
  sentence: SentenceTiming;
  index: number;
  isActive: boolean;
  onClick: () => void;
}

const SentenceSpan = React.forwardRef<HTMLSpanElement, SentenceSpanProps>(
  function SentenceSpan(
    { sentence, index, isActive, onClick },
    ref
  ) {
    return (
          <span
            ref={ref}
            role="button"
            tabIndex={0}
            onClick={(e) => {
              // Left-click navigates to sentence
              e.preventDefault();
              onClick();
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                onClick();
              }
            }}
            className={cn(
              "cursor-pointer rounded-sm px-0.5 py-0.5 transition-colors",
              "hover:bg-indigo-100 dark:hover:bg-indigo-900/30",
              "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
              isActive &&
                "bg-indigo-100 font-medium text-indigo-900 dark:bg-indigo-900/40 dark:text-indigo-100",
              !isActive && "text-foreground"
            )}
            aria-label={`Sentence ${index + 1}: ${sentence.text.slice(0, 50)}${sentence.text.length > 50 ? "..." : ""}`}
            aria-current={isActive ? "true" : undefined}
          >
            {sentence.text}{" "}
          </span>
    );
  }
);
