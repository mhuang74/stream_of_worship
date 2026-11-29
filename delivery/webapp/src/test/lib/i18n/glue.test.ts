import { describe, it, expect } from "vitest";

import { LOCALES, messages } from "@/lib/i18n/messages";

const GLUE_KEYS = Object.keys(messages.en).filter((key) => key.startsWith("glue."));
const JARGON = ["glue", "take", "descriptor", "job", "prompt"];

describe("glue i18n", () => {
  it("defines the AI-transition namespace in both locales with identical keys", () => {
    expect(GLUE_KEYS.length).toBeGreaterThan(20);
    for (const key of GLUE_KEYS) {
      expect(messages["zh-Hant"][key as keyof typeof messages.en]).toBeTruthy();
    }
  });

  it("uses the approved English wording and never leaks internal vocabulary", () => {
    expect(messages.en["glue.title"]).toBe("Generated Transition");
    expect(messages["zh-Hant"]["glue.title"]).toBe("生成轉場");
    for (const locale of LOCALES) {
      for (const key of GLUE_KEYS) {
        // "can take an hour or longer" is approved product copy, not the take noun.
        const value = messages[locale][key as keyof typeof messages.en]
          .toLowerCase()
          .replace("can take an hour or longer", "");
        for (const term of JARGON) {
          expect(value, `${locale}:${key}`).not.toContain(term);
        }
      }
    }
  });

  it("uses respectful Traditional Chinese register and full-width punctuation", () => {
    expect(messages["zh-Hant"]["glue.stale.recording"]).toContain("。");
    expect(messages["zh-Hant"]["glue.job.takingLonger"]).toContain("你");
    expect(messages["zh-Hant"]["glue.reason.stale"]).toBe(
      "這段生成轉場是用其他設定製作的。"
    );
    expect(messages["zh-Hant"]["glue.reason.unsavedDraft"]).toBe(
      "請先儲存編排變更再繼續。"
    );
    expect(messages["zh-Hant"]["glue.reason.unsavedDraft"]).not.toContain(",");
  });
});
