"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { SettingsForm } from "@/components/settings/SettingsForm";
import type { UserSettingsData } from "@/components/settings/SettingsForm";
import { SettingsSkeleton } from "@/components/settings/SettingsSkeleton";
import { AccountSettings } from "@/components/settings/AccountSettings";
import { FontPreviewStylesheets } from "@/components/fonts/FontPreviewStylesheets";
import { BuildStamp } from "@/components/system/BuildStamp";
import { toast } from "sonner";
import { useLocale } from "@/hooks/useLocale";
import { useOfflineRedirect } from "@/hooks/useOfflineRedirect";

const DEFAULT_SETTINGS: UserSettingsData = {
  offlineAutoCache: true,
  defaultGapBeats: 2.0,
  defaultVideoTemplate: "midnight",
  defaultResolution: "720p",
  lyricsLoopWindowSeconds: 3.0,
  defaultFontSizePreset: "M",
  defaultFontFamily: "noto_serif_tc",
  defaultKeyShiftSemitones: 0,
  timingReviewFont: "sans",
  locale: "en",
};

async function fetchSettings(): Promise<UserSettingsData> {
  const res = await fetch("/api/settings");
  if (!res.ok) throw new Error("settings_failed");
  const data = await res.json();
  return { ...DEFAULT_SETTINGS, ...data.settings };
}

export default function SettingsPage() {
  const router = useRouter();
  useOfflineRedirect();
  const { t, setLocale } = useLocale();
  const [settings, setSettings] = useState<UserSettingsData | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isSaving, setIsSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;

    async function loadSettings() {
      try {
        setIsLoading(true);
        setError(null);
        const nextSettings = await fetchSettings();
        if (!cancelled) {
          setSettings(nextSettings);
        }
      } catch {
        if (!cancelled) {
          setError(t("settings.failedLoad"));
        }
      } finally {
        if (!cancelled) {
          setIsLoading(false);
        }
      }
    }

    loadSettings();

    return () => {
      cancelled = true;
    };
  }, [t]);

  async function handleSave(updated: UserSettingsData) {
    setIsSaving(true);
    try {
      const res = await fetch("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(updated),
      });

      if (!res.ok) {
        if (res.status === 401) {
          router.push("/login");
          return;
        }
        const data = await res.json();
        console.error("Failed to save settings:", data.error);
        throw new Error(t("settings.failedSave"));
      }

      setSettings(updated);
      setLocale(updated.locale);
      toast.success(t("settings.saved"));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("settings.failedSave"));
    } finally {
      setIsSaving(false);
    }
  }

  return (
    <div className="px-4 py-6 max-w-2xl mx-auto">
      <FontPreviewStylesheets />
      <h1 className="text-2xl font-bold mb-6">{t("settings.title")}</h1>

      {isLoading && <SettingsSkeleton />}

      {error && !isLoading && (
        <p className="text-destructive">{error}</p>
      )}

      {settings && !isLoading && (
        <>
          <div className="mt-8 border-t pt-6">
            <h2 className="text-lg font-semibold mb-3">{t("settings.section.account")}</h2>
            <AccountSettings />
          </div>
          <div className="mt-8 border-t pt-6">
            <h2 className="text-lg font-semibold mb-3">{t("settings.section.preferences")}</h2>
            <SettingsForm initialSettings={settings} onSave={handleSave} isSaving={isSaving} />
          </div>
        </>
      )}

      <div className="mt-8 border-t pt-6">
        <BuildStamp />
      </div>
    </div>
  );
}
