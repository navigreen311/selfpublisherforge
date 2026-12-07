"use client";

import * as React from "react";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { cn } from "@/lib/utils";
import type { WizardStep } from "@/components/shared/onboarding-wizard";

/**
 * The shared OnboardingWizard (components/shared/onboarding-wizard.tsx) keeps
 * its step in local state, always starting at 0, and reports nothing. Resuming
 * where the user left off needs a starting step and a step-change callback.
 * That file is outside P-22's list, so this route-private variant adds the two
 * props; it renders the same markup. Folding `initialStep`/`onStepChange` into
 * the shared component and deleting this file is a follow-up.
 */
interface ResumableWizardProps {
  steps: WizardStep[];
  initialStep?: number;
  onStepChange?: (index: number) => void;
  onComplete: () => void;
  onSkip?: () => void;
  isLoading?: boolean;
  className?: string;
}

export function ResumableWizard({
  steps,
  initialStep = 0,
  onStepChange,
  onComplete,
  onSkip,
  isLoading = false,
  className,
}: ResumableWizardProps) {
  const [currentStep, setCurrentStep] = React.useState(() =>
    Math.min(Math.max(initialStep, 0), steps.length - 1)
  );
  const [transitioning, setTransitioning] = React.useState(false);
  const step = steps[currentStep];
  const progress = ((currentStep + 1) / steps.length) * 100;
  const isLast = currentStep === steps.length - 1;
  const busy = isLoading || transitioning;

  const goTo = (index: number) => {
    setCurrentStep(index);
    onStepChange?.(index);
  };

  const handleNext = async () => {
    if (busy) return;
    if (step.onBeforeNext) {
      setTransitioning(true);
      try {
        await step.onBeforeNext();
      } catch {
        setTransitioning(false);
        return;
      }
      setTransitioning(false);
    }
    if (isLast) onComplete();
    else goTo(currentStep + 1);
  };

  const handleSkip = () => {
    if (busy) return;
    if (isLast) onComplete();
    else goTo(currentStep + 1);
  };

  const handleBack = () => {
    if (busy) return;
    goTo(Math.max(0, currentStep - 1));
  };

  return (
    <div className={cn("mx-auto w-full max-w-2xl", className)}>
      <div className="mb-8">
        <div className="mb-2 flex items-center justify-between">
          <span className="text-sm text-muted-foreground">
            Step {currentStep + 1} of {steps.length}
          </span>
          {onSkip && (
            <Button variant="ghost" size="sm" onClick={onSkip} disabled={busy}>
              Skip setup
            </Button>
          )}
        </div>
        <Progress value={progress} className="h-2" />
        <div className="mt-2 flex justify-between">
          {steps.map((s, i) => (
            <div
              key={s.id}
              className={cn("text-xs", i <= currentStep ? "font-medium text-primary" : "text-muted-foreground")}
            >
              {s.title}
            </div>
          ))}
        </div>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>{step.title}</CardTitle>
          {step.description && <CardDescription>{step.description}</CardDescription>}
        </CardHeader>
        <CardContent>{step.content}</CardContent>
        <CardFooter className="flex justify-between">
          <Button variant="outline" onClick={handleBack} disabled={currentStep === 0 || busy}>
            Back
          </Button>
          <div className="flex gap-2">
            {step.isOptional && !isLast && (
              <Button variant="ghost" onClick={handleSkip} disabled={busy}>
                Skip
              </Button>
            )}
            <Button onClick={handleNext} disabled={busy}>
              {busy && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              {isLast ? "Complete" : "Continue"}
            </Button>
          </div>
        </CardFooter>
      </Card>
    </div>
  );
}
