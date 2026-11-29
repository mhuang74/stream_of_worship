import { describe, it, expect, vi, beforeEach, afterEach, type Mock } from "vitest"
import { screen, fireEvent, waitFor } from "@testing-library/react"
import { renderWithLocale as render } from "@/test/render"
import { RenderForm } from "@/components/render/RenderForm"
import type { GlueRenderPreflight } from "@/lib/db/songsets"

vi.mock("next/link", () => ({
  default: ({ children, href }: { children: React.ReactNode; href: string }) => (
    <a href={href}>{children}</a>
  ),
}))

const preflight: GlueRenderPreflight = {
  code: "GLUE_NOT_READY",
  glues: [
    {
      fromItemId: "item-a",
      toItemId: "item-b",
      fromTitle: "Amazing Grace",
      toTitle: "Holy Holy Holy",
      reasonCode: "GLUE_NOT_READY",
      staleChange: null,
    },
    {
      fromItemId: "item-b",
      toItemId: "item-c",
      fromTitle: "Holy Holy Holy",
      toTitle: "Great Is Thy Faithfulness",
      reasonCode: "GLUE_STALE_SNAPSHOT",
      staleChange: null,
    },
  ],
}

describe("RenderForm AI-transition preflight", () => {
  const onSubmit = vi.fn()
  const onCancel = vi.fn()
  const onGluePreflightChanged = vi.fn()
  let fetchMock: Mock

  beforeEach(() => {
    vi.clearAllMocks()
    fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ ok: true }),
    })
    vi.stubGlobal("fetch", fetchMock)
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  function renderForm(locale?: "en" | "zh-Hant", glues = preflight.glues) {
    return render(
      <RenderForm
        songsetId="test-songset"
        onSubmit={onSubmit}
        onCancel={onCancel}
        isSubmitting={false}
        gluePreflight={{ ...preflight, glues }}
        onGluePreflightChanged={onGluePreflightChanged}
      />,
      locale
    )
  }

  it("links each boundary to its own row in the editor", () => {
    renderForm("en", [
      { ...preflight.glues[0], target: "intro" },
      { ...preflight.glues[1], target: "outro" },
    ])
    const links = screen.getAllByRole("link", { name: "Open editor" })
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      "/songsets/test-songset?glueTarget=intro",
      "/songsets/test-songset?glueTarget=outro",
    ])
  })

  it("renders a blocking panel per Junction with a reason and remedies", () => {
    renderForm()

    expect(screen.getByTestId("render-glue-preflight")).toBeInTheDocument()
    expect(screen.getByText("Generated Transitions need attention")).toBeInTheDocument()
    expect(screen.getByText("Amazing Grace")).toBeInTheDocument()
    expect(screen.getAllByText("Holy Holy Holy")).toHaveLength(2)
    expect(
      screen.getByText(
        "The selected Generated Transition audio is unavailable."
      )
    ).toBeInTheDocument()

    expect(screen.queryByRole("button", { name: "Retry (free)" })).not.toBeInTheDocument()
    expect(screen.queryByRole("link", { name: "Try another (paid)" })).not.toBeInTheDocument()
    expect(screen.getAllByRole("link", { name: "Open editor" })[0]).toHaveAttribute(
      "href",
      "/songsets/test-songset?glueItem=item-a"
    )
    expect(
      screen.getAllByRole("button", {
        name: "Disable Generated Transitions and use ordinary transitions",
      })
    ).toHaveLength(2)

    expect(screen.getByRole("button", { name: "Start Render" })).toBeDisabled()
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it("uses Traditional Chinese 轉場 copy without provider vocabulary", () => {
    renderForm("zh-Hant")

    expect(screen.getByText("生成轉場需要處理")).toBeInTheDocument()
    expect(
      screen.getByText("目前無法使用已選取的生成轉場音訊。")
    ).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "免費重試" })).not.toBeInTheDocument()
    expect(
      screen.getAllByRole("button", { name: "關閉生成轉場，改用一般轉場" })
    ).toHaveLength(2)
  })

  it("confirms disabling one Junction and patches only its item", async () => {
    renderForm()

    fireEvent.click(
      screen.getAllByRole("button", {
        name: "Disable Generated Transitions and use ordinary transitions",
      })[0]
    )

    const dialog = await screen.findByRole("alertdialog")
    expect(dialog).toHaveTextContent("Amazing Grace")
    expect(dialog).toHaveTextContent("Holy Holy Holy")

    fireEvent.click(
      screen.getByRole("button", { name: "Disable and use ordinary transitions" })
    )

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/songsets/test-songset/items",
        expect.objectContaining({
          method: "PATCH",
          body: JSON.stringify({ itemId: "item-a", glueActiveTakeId: null }),
        })
      )
    })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(onGluePreflightChanged).toHaveBeenCalledTimes(1))
  })
})
