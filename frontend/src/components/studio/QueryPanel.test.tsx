import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/auth", () => ({ authFetch: vi.fn() }));
vi.mock("@/lib/api", () => ({ queryNL: vi.fn() }));
vi.mock("@/context/MemoryModeContext", () => ({ useMemoryMode: () => ({ memoryMode: "off" }) }));

import { authFetch } from "@/lib/auth";
import QueryPanel from "./QueryPanel";

describe("QueryPanel", () => {
  it("shows a streamed answer with all its lines", async () => {
    const wire = 'data: First line.\n\ndata: \ndata: \ndata: \n\ndata: - item one\ndata: \n\ndata: - item two\n\ndata:  ends.\n\nevent: meta\ndata: {"query_id": "q1", "citations": [{"ref": "n1", "label": "Zephyr"}]}\n\ndata: [DONE]\n\n';
    const bytes = new TextEncoder().encode(wire);
    const body = new ReadableStream({
      start(controller) {
        for (let i = 0; i < bytes.length; i += 5) controller.enqueue(bytes.slice(i, i + 5));
        controller.close();
      },
    });
    vi.mocked(authFetch).mockResolvedValue({ ok: true, body } as never);
    render(<QueryPanel />);

    const question = screen.getByPlaceholderText("Ask anything about the graph...");
    fireEvent.change(question, { target: { value: "What is there?" } });
    fireEvent.keyDown(question, { key: "Enter" });

    const cited = await screen.findByText(/Zephyr/);
    const answer = screen.getByText(/First line/);
    expect(answer.textContent).toBe("First line.\n\n- item one\n- item two ends.");
    expect(answer.className).toContain("whitespace-pre-wrap");
    expect(cited.textContent).toBe("[n1] Zephyr");
    await waitFor(() => expect(screen.getByText("Was this right?")).toBeTruthy());
  });
});
