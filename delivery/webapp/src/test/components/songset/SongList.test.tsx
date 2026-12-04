import { describe, it, expect, vi } from "vitest";
import { screen, fireEvent, waitFor, act } from "@testing-library/react";
import type { DragEndEvent } from "@dnd-kit/core";
import { renderWithLocale as render } from "@/test/render";
import { SongList, SongListItem } from "@/components/songset/SongList";
import type { ResolvedGlueJunction } from "@/lib/glue/resolve";

// Captured DndContext id values across renders, for hydration-stability assertions.
const capturedDndContextIds: string[] = [];
// The current DndContext handler, so a test can complete a drag by hand.
let capturedOnDragEnd: ((event: DragEndEvent) => void) | null = null;

// Mock dnd-kit
vi.mock("@dnd-kit/core", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@dnd-kit/core")>();
  return {
    ...actual,
    DndContext: ({
      id,
      children,
      onDragEnd,
    }: {
      id?: string;
      children: React.ReactNode;
      onDragEnd?: (event: DragEndEvent) => void;
    }) => {
      if (id) capturedDndContextIds.push(id);
      capturedOnDragEnd = onDragEnd ?? null;
      return <div data-testid="dnd-context" data-id={id}>{children}</div>;
    },
    useSensor: vi.fn(() => ({})),
    useSensors: vi.fn(() => []),
    closestCenter: vi.fn(),
    PointerSensor: vi.fn(),
    KeyboardSensor: vi.fn(),
  };
});

vi.mock("@dnd-kit/sortable", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@dnd-kit/sortable")>();
  return {
    ...actual,
    SortableContext: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
    useSortable: vi.fn(() => ({
      attributes: {},
      listeners: {},
      setNodeRef: vi.fn(),
      transform: null,
      transition: null,
      isDragging: false,
    })),
    verticalListSortingStrategy: {},
    sortableKeyboardCoordinates: vi.fn(),
    arrayMove: vi.fn((items, from, to) => {
      const result = [...items];
      const [removed] = result.splice(from, 1);
      result.splice(to, 0, removed);
      return result;
    }),
  };
});

vi.mock("@dnd-kit/utilities", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@dnd-kit/utilities")>();
  return {
    ...actual,
    CSS: {
      Transform: {
        toString: vi.fn(() => ""),
      },
    },
  };
});

vi.mock("@/contexts/AudioPlayerContext", () => ({
  useAudioPlayerContext: () => ({
    currentTrack: null,
    state: { isPlaying: false },
    play: vi.fn(),
  }),
}));

vi.mock("@/lib/r2/public-url", () => ({
  getPublicAudioUrl: vi.fn(() => null),
}));

vi.mock("sonner", () => ({
  toast: {
    error: vi.fn(),
  },
}));

// Mock useSongLyrics
vi.mock("@/hooks/useSongLyrics", () => ({
  useSongLyrics: () => ({
    lrcContent: null,
    lines: null,
    loading: false,
    error: null,
  }),
  clearLyricsCache: vi.fn(),
}));

// jsdom doesn't implement scrollIntoView
Element.prototype.scrollIntoView = vi.fn();

describe("SongList", () => {
  const mockItems: SongListItem[] = [
    {
      id: "item-1",
      songId: "song-1",
      position: 0,
      song: {
        id: "song-1",
        title: "Amazing Grace",
        composer: "John Newton",
        lyricist: null,
        albumName: "Hymns",
        musicalKey: "G",
      },
      recording: {
        contentHash: "abc123",
        hashPrefix: "ab",
        durationSeconds: 180,
        tempoBpm: 120,
        musicalKey: "G",
        sections: [{ label: "Verse", start: 0, end: 30 }],
        beats: [0, 30],
      },
      gapBeats: 2,
      crossfadeEnabled: 0,
      keyShiftSemitones: 0,
      tempoRatio: 1.0,
      arrangementSteps: null,
      arrangedDurationSeconds: 180,
      arrangementAnalysisAvailable: true,
    },
    {
      id: "item-2",
      songId: "song-2",
      position: 1,
      song: {
        id: "song-2",
        title: "How Great Thou Art",
        composer: "Stuart Hine",
        lyricist: null,
        albumName: "Hymns",
        musicalKey: "A",
      },
      recording: {
        contentHash: "def456",
        hashPrefix: "de",
        durationSeconds: 240,
        tempoBpm: 100,
        musicalKey: "A",
        sections: [{ label: "Verse", start: 0, end: 30 }],
        beats: [0, 30],
      },
      gapBeats: 2,
      crossfadeEnabled: 1,
      keyShiftSemitones: 0,
      tempoRatio: 1.0,
      markedLineCount: 3,
      arrangementSteps: null,
      arrangedDurationSeconds: 240,
      arrangementAnalysisAvailable: true,
    },
  ];

  const defaultProps = {
    items: mockItems,
    onReorder: vi.fn(),
    onRemove: vi.fn(),
    onEditTransition: vi.fn(),
    onEditArrangement: vi.fn(),
  };

  const renderList = (props = {}) => {
    return render(<SongList {...defaultProps} {...props} />);
  };

  describe("rendering", () => {
    it("renders all songs in the list", () => {
      renderList();
      expect(screen.getByText("Amazing Grace")).toBeInTheDocument();
      expect(screen.getByText("How Great Thou Art")).toBeInTheDocument();
    });

    it("renders play buttons for each song", () => {
      renderList();
      const playButtons = screen.getAllByRole("button", { name: /play/i });
      expect(playButtons.length).toBe(2);
    });

    it("renders song metadata (composer, duration, key)", () => {
      renderList();
      expect(screen.getByText(/John Newton/)).toBeInTheDocument();
      expect(screen.getByText(/3:00/)).toBeInTheDocument();
      // Key is shown in the metadata row
      expect(screen.getAllByText(/G/).length).toBeGreaterThan(0);
    });

    it("renders album name", () => {
      renderList();
      expect(screen.getAllByTestId("song-album").length).toBe(2);
      expect(screen.getAllByTestId("song-album")[0]).toHaveTextContent("Hymns");
    });

    it("renders marked lines badge when songs have marked lines", () => {
      renderList();
      expect(screen.getByText(/3 marked/)).toBeInTheDocument();
    });

    it("renders empty state when no items", () => {
      renderList({ items: [] });
      expect(screen.getByText(/No songs in this songset/i)).toBeInTheDocument();
      expect(screen.getByText(/Tap the \+ button to add songs/i)).toBeInTheDocument();
    });

    it("localizes the empty state in zh-Hant", () => {
      render(<SongList {...defaultProps} items={[]} />, "zh-Hant");
      expect(screen.getByText("這個敬拜歌單還沒有詩歌")).toBeInTheDocument();
    });
  });

  describe("interactions", () => {
    it("calls onRemove when remove button clicked then delete confirmed", async () => {
      const onRemove = vi.fn();
      renderList({ onRemove });

      const removeButtons = screen.getAllByRole("button", { name: /remove/i });
      fireEvent.click(removeButtons[0]);

      const confirmButton = await screen.findByRole("button", { name: /confirm delete/i });
      fireEvent.click(confirmButton);

      await waitFor(() => {
        expect(onRemove).toHaveBeenCalledWith("item-1");
      });
    });

    it("calls onEditTransition when transition button clicked", async () => {
      const onEditTransition = vi.fn();
      renderList({ onEditTransition });

      // Find transition buttons (only for non-first songs)
      const transitionButtons = screen.getAllByRole("button", { name: /gap/i });
      fireEvent.click(transitionButtons[0]);

      await waitFor(() => {
        expect(onEditTransition).toHaveBeenCalledWith("item-2");
      });
    });

    it("renders an always-visible Arrange action on every row", () => {
      renderList();
      expect(screen.getByTestId("arrange-button-item-1")).toBeInTheDocument();
      expect(screen.getByTestId("arrange-button-item-2")).toBeInTheDocument();
    });

    it("calls onEditArrangement when the Arrange action is clicked", () => {
      const onEditArrangement = vi.fn();
      renderList({ onEditArrangement });

      fireEvent.click(screen.getByTestId("arrange-button-item-1"));

      expect(onEditArrangement).toHaveBeenCalledWith("item-1");
    });

    it("disables Arrange when analysis is unavailable and no arrangement is saved", () => {
      const item = {
        ...mockItems[0],
        recording: mockItems[0].recording
          ? { ...mockItems[0].recording, sections: null, beats: [] }
          : null,
        arrangementSteps: null,
        arrangementAnalysisAvailable: false,
      };
      renderList({ items: [item] });

      expect(screen.getByTestId("arrange-button-item-1")).toBeDisabled();
    });

    it("keeps Arrange enabled for a saved arrangement even when analysis is unavailable", () => {
      const item = {
        ...mockItems[0],
        recording: mockItems[0].recording
          ? { ...mockItems[0].recording, sections: null, beats: [] }
          : null,
        arrangementSteps:
          '{"version":1,"steps":[{"sectionIndex":0,"label":"Verse","startSeconds":0,"endSeconds":10}]}',
        arrangedDurationSeconds: 10,
        arrangementAnalysisAvailable: false,
      };
      renderList({ items: [item] });

      expect(screen.getByTestId("arrange-button-item-1")).not.toBeDisabled();
    });

    it("shows the Arranged badge and arranged duration", () => {
      const item = {
        ...mockItems[0],
        arrangementSteps:
          '{"version":1,"steps":[{"sectionIndex":0,"label":"Verse","startSeconds":0,"endSeconds":120}]}',
        arrangedDurationSeconds: 120,
        arrangementAnalysisAvailable: true,
      };
      renderList({ items: [item] });

      expect(screen.getByText("Arranged")).toBeInTheDocument();
      expect(screen.getByTestId("arranged-duration")).toHaveTextContent("2:00");
      expect(screen.getByTestId("original-duration")).toHaveTextContent("3:00");
    });

    it("marks an invalid arrangement's duration as unavailable", () => {
      const item = {
        ...mockItems[0],
        arrangementSteps: "not-json",
        arrangedDurationSeconds: null,
        arrangementAnalysisAvailable: true,
      };
      renderList({ items: [item] });

      expect(screen.getByTestId("arranged-invalid")).toHaveTextContent(
        "Duration unavailable"
      );
    });
  });

  describe("item duplication", () => {
    it("renders no duplicate control when the host supplies no callback", () => {
      renderList();

      expect(screen.queryByTestId("duplicate-item-item-1")).not.toBeInTheDocument();
    });

    it("calls the host callback with the Item id", () => {
      const onDuplicateItem = vi.fn();
      renderList({ onDuplicateItem });

      fireEvent.click(screen.getByTestId("duplicate-item-item-1"));

      expect(onDuplicateItem).toHaveBeenCalledWith("item-1");
    });

    it("disables duplicate and remove while another Item mutation is pending", () => {
      renderList({ onDuplicateItem: vi.fn(), isItemMutationPending: true });

      expect(screen.getByTestId("duplicate-item-item-1")).toBeDisabled();
      expect(
        screen.getByRole("button", { name: /remove amazing grace/i })
      ).toBeDisabled();
    });

    it("disables duplicate while a render owns the Item order", () => {
      renderList({ onDuplicateItem: vi.fn(), isDuplicateDisabled: true });

      expect(screen.getByTestId("duplicate-item-item-1")).toBeDisabled();
    });
  });

  describe("drag and drop", () => {
    it("renders drag handles for each item", () => {
      renderList();
      const dragHandles = screen.getAllByRole("button", { name: /drag to reorder/i });
      expect(dragHandles.length).toBe(2);
    });

    it("does not render drag handles in readOnly mode", () => {
      renderList({ readOnly: true });
      const dragHandles = screen.queryAllByRole("button", { name: /drag to reorder/i });
      expect(dragHandles.length).toBe(0);
    });

    it("passes a non-empty stable id to DndContext (hydration-safe)", () => {
      capturedDndContextIds.length = 0;
      const { rerender } = renderList();

      const dndContext = screen.getByTestId("dnd-context");
      const firstId = dndContext.getAttribute("data-id");
      expect(firstId).toBeTruthy();
      expect(capturedDndContextIds[0]).toBe(firstId);

      // Re-rendering the same component instance must produce the same id,
      // mirroring the SSR/hydration invariant that React's useId guarantees.
      rerender(<SongList {...defaultProps} />);
      expect(capturedDndContextIds[1]).toBe(firstId);
    });
  });

  describe("reorder confirmation", () => {
    const thirdItem: SongListItem = {
      ...mockItems[1],
      id: "item-3",
      position: 2,
      song: { ...mockItems[1].song!, id: "song-3", title: "Be Thou My Vision" },
    };
    const ready = { state: "ready" } as ResolvedGlueJunction;

    /** Completes one drag by hand: dnd-kit is mocked to expose its handler. */
    const drag = (activeId: string, overId: string) => {
      act(() => {
        capturedOnDragEnd?.({ active: { id: activeId }, over: { id: overId } } as DragEndEvent);
      });
    };

    it("asks first, naming the take and the new pairing, and only then reorders", () => {
      const onReorder = vi.fn();
      renderList({
        onReorder,
        items: [{ ...mockItems[0], glue: ready }, mockItems[1], thirdItem],
      });

      drag("item-1", "item-2");

      expect(screen.getByTestId("reorder-confirm")).toBeInTheDocument();
      expect(screen.getByText("Amazing Grace → How Great Thou Art")).toBeInTheDocument();
      expect(screen.getByText("Amazing Grace now meets Be Thou My Vision")).toBeInTheDocument();
      expect(onReorder).not.toHaveBeenCalled();

      fireEvent.click(screen.getByTestId("reorder-confirm-action"));

      expect(onReorder).toHaveBeenCalledTimes(1);
      expect(onReorder.mock.calls[0][0].map((item: SongListItem) => item.id)).toEqual([
        "item-2",
        "item-1",
        "item-3",
      ]);
      expect(screen.queryByTestId("reorder-confirm")).toBeNull();
    });

    it("leaves the order untouched when the user keeps it", () => {
      const onReorder = vi.fn();
      renderList({
        onReorder,
        items: [{ ...mockItems[0], glue: ready }, mockItems[1], thirdItem],
      });

      drag("item-1", "item-2");
      fireEvent.click(screen.getByTestId("reorder-cancel"));

      expect(onReorder).not.toHaveBeenCalled();
      expect(screen.queryByTestId("reorder-confirm")).toBeNull();
    });

    it("says the song now ends the Songset when the drag makes it last", () => {
      const onReorder = vi.fn();
      renderList({ onReorder, items: [{ ...mockItems[0], glue: ready }, mockItems[1]] });

      drag("item-1", "item-2");

      expect(screen.getByText("Amazing Grace now ends the Songset")).toBeInTheDocument();
      expect(onReorder).not.toHaveBeenCalled();
    });

    it("reorders immediately when no in-use take depends on the pairing", () => {
      for (const glue of [undefined, { state: "stale" } as ResolvedGlueJunction]) {
        const onReorder = vi.fn();
        const { unmount } = renderList({
          onReorder,
          items: [{ ...mockItems[0], glue }, mockItems[1], thirdItem],
        });

        drag("item-1", "item-2");

        expect(screen.queryByTestId("reorder-confirm")).toBeNull();
        expect(onReorder).toHaveBeenCalledTimes(1);
        unmount();
      }
    });
  });

  describe("readOnly mode", () => {
    it("does not show remove buttons in readOnly mode", () => {
      renderList({ readOnly: true });
      const removeButtons = screen.queryAllByRole("button", { name: /remove/i });
      expect(removeButtons.length).toBe(0);
    });
  });

  describe("highlight", () => {
    it("calls onHighlightConsumed only after the ring is shown and dismissed", () => {
      vi.useFakeTimers();
      try {
        const onHighlightConsumed = vi.fn();
        renderList({ highlightSongId: "song-2", onHighlightConsumed });

        // Let the requestAnimationFrame retry loop find the target element.
        vi.advanceTimersByTime(100);
        // Ring is shown; highlight must not be consumed yet.
        expect(onHighlightConsumed).not.toHaveBeenCalled();

        // Advance past the 3s dismiss timer.
        vi.advanceTimersByTime(3000);
        expect(onHighlightConsumed).toHaveBeenCalledTimes(1);
      } finally {
        vi.useRealTimers();
      }
    });

    it("does not call onHighlightConsumed when there is no highlight", () => {
      const onHighlightConsumed = vi.fn();
      renderList({ onHighlightConsumed });
      expect(onHighlightConsumed).not.toHaveBeenCalled();
    });
  });
});
