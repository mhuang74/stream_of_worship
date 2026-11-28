import { describe, expect, it } from "vitest"

import {
  hasCustomTitleCardText,
  normalizeTitleCardLines,
} from "@/lib/render/title-card-text"

describe("normalizeTitleCardLines", () => {
  it("keeps interior blank lines", () => {
    expect(normalizeTitleCardLines(["A", "", "B"])).toEqual(["A", "", "B"])
  })

  it("drops leading and trailing blanks", () => {
    expect(normalizeTitleCardLines(["", "", "A", ""])).toEqual(["A"])
  })

  it("returns no lines for whitespace-only input", () => {
    expect(normalizeTitleCardLines(["  "])).toEqual([])
  })

  it("trims each kept line and drops CRLF carriage returns", () => {
    expect(normalizeTitleCardLines(["  主日敬拜\r", "", " 詩歌一 "])).toEqual([
      "主日敬拜",
      "",
      "詩歌一",
    ])
  })

  it("keeps several interior blanks", () => {
    expect(normalizeTitleCardLines(["A", "", "", "B"])).toEqual(["A", "", "", "B"])
  })
})

describe("hasCustomTitleCardText", () => {
  it("is false for blank-only lines", () => {
    expect(hasCustomTitleCardText(["", "  "])).toBe(false)
  })

  it("is true once any line has text", () => {
    expect(hasCustomTitleCardText(["", "主日敬拜"])).toBe(true)
  })
})
