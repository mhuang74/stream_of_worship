"use client";

import { useId } from "react";
import { Volume2 } from "lucide-react";
import { Label } from "@/components/ui/label";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { useLocale } from "@/hooks/useLocale";
import { formatBeatCount, secondsPerBeat } from "@/lib/musical-time";
import type { TransitionSettings } from "@/components/songset/TransitionPanel";

const DEFAULT_SECONDS = 2;
const STEP_SECONDS = 0.5;
const MAX_SECONDS = 5;

export function CrossfadeControl({ settings, incomingBpm, onChange }: {
  settings: TransitionSettings;
  incomingBpm?: number | null;
  onChange: (patch: Partial<TransitionSettings>) => void;
}) {
  const { t, locale } = useLocale();
  const id = useId();
  const beatSeconds = secondsPerBeat(incomingBpm);
  const duration = settings.crossfadeDurationSeconds ?? DEFAULT_SECONDS;
  const stepBeats = STEP_SECONDS / beatSeconds;
  const maxBeats = MAX_SECONDS / beatSeconds;
  const durationBeats = duration / beatSeconds;
  const label = t("control.crossfadeDuration");
  const beatLabel = (beats: number) => t("glue.beatsOption").replace("{beats}", formatBeatCount(beats, locale));

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <Label htmlFor={id} className="flex items-center gap-2 text-sm">
          <Volume2 className="size-4" />
          {t("control.crossfade")}
        </Label>
        <Switch
          id={id}
          checked={settings.crossfadeEnabled}
          onCheckedChange={(enabled) => onChange({
            crossfadeEnabled: enabled,
            ...(enabled && !settings.crossfadeDurationSeconds ? { crossfadeDurationSeconds: DEFAULT_SECONDS } : {}),
          })}
        />
      </div>
      {settings.crossfadeEnabled && (
        <div className="space-y-2 pl-6">
          <div className="flex justify-between gap-2 text-xs">
            <span>{label}</span>
            <span className="tabular-nums">{beatLabel(durationBeats)}</span>
          </div>
          <Slider
            thumbAlignment="center"
            value={[Math.max(stepBeats, Math.min(maxBeats, durationBeats))]}
            min={stepBeats}
            max={maxBeats}
            step={stepBeats}
            getAriaLabel={() => label}
            getAriaValueText={(_, beats) => beatLabel(beats)}
            onValueChange={(value) => {
              const beats = Array.isArray(value) ? value[0] : value;
              onChange({
                crossfadeDurationSeconds: Math.round(beats / stepBeats) * STEP_SECONDS,
              });
            }}
          />
        </div>
      )}
    </div>
  );
}
