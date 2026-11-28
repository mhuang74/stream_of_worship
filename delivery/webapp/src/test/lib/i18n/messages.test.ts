import { describe, it, expect } from "vitest";
import { LOCALES, messages, mergeMessages, bundle, optionKey } from "@/lib/i18n/messages";
import { TEMPLATES } from "@/lib/constants";

describe("i18n messages", () => {
  it("has exactly the two supported locales", () => {
    expect([...LOCALES].sort()).toEqual(["en", "zh-Hant"]);
  });

  it("defines every key in both locales (no orphans, no blanks)", () => {
    const enKeys = Object.keys(messages.en).sort();
    const zhKeys = Object.keys(messages["zh-Hant"]).sort();
    expect(zhKeys).toEqual(enKeys);
  });

  it("has a non-empty translation for every key in every locale", () => {
    for (const locale of LOCALES) {
      for (const key of Object.keys(messages.en)) {
        const value = messages[locale][key as keyof typeof messages.en];
        expect(value.trim(), `${locale}:${key}`).toBeTruthy();
      }
    }
  });

  it("defines every Listen dialog key in both locales (issue #297)", () => {
    const listenKeys = [
      "songsets.action.listen",
      "songsets.listen.loadingSongset",
      "songsets.listen.loading",
      "songsets.listen.loadingIndeterminate",
      "songsets.listen.preparingNext",
      "songsets.listen.untitled",
      "songsets.listen.action.retry",
      "songsets.listen.seekAria",
      "songsets.listen.currentItem",
      "songsets.listen.error.noRecording",
      "songsets.listen.error.invalidArrangement",
      "songsets.listen.error.deletedRecording",
      "songsets.listen.error.playbackFailed",
      "songsets.listen.error.notFound",
      "songsets.listen.error.build",
      "songsets.listen.error.empty",
    ];

    for (const locale of LOCALES) {
      for (const key of listenKeys) {
        expect(
          messages[locale][key as keyof typeof messages.en],
          `${locale}:${key}`
        ).toBeTruthy();
      }
    }
  });

  it("labels every video template through optionKey in both locales", () => {
    for (const tmpl of TEMPLATES) {
      const key = optionKey.template(tmpl.value);
      expect(messages.en[key], `en:${key}`).toBe(tmpl.label);
      expect(messages["zh-Hant"][key], `zh-Hant:${key}`).toBeTruthy();
    }
  });

  it("throws when a key is duplicated across bundles (no silent overwrite)", () => {
    const a = bundle({ en: { dup: "a" }, "zh-Hant": { dup: "a" } });
    const b = bundle({ en: { dup: "b" }, "zh-Hant": { dup: "b" } });
    expect(() => mergeMessages(a, b)).toThrow(/duplicate message key "dup"/);
  });
});
